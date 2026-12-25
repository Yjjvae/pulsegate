#!/usr/bin/env python3
"""A3.3 read-only fixed-slot transport adapter. No deployment/fault actions."""
from __future__ import annotations
import argparse,base64,errno,hashlib,ipaddress,json,os,re,selectors,signal,socket,stat,sys,time
from pathlib import Path
from dataclasses import dataclass
import fixed_sampler as core

NS=core.NS
MAX_HEAD=32768
MAX_BODY=1024*1024
MAX_WIRE=MAX_BODY+256*1024
MAX_READ=65536
CORE_SHA="50ca38c7a235dd8d3827ee666c74311e7f372a7436c2e57ce7adedd99cae2d67"
FIELDS={"id":("id",),"subject":("subject",),"description":("description",),
        "project_id":("project","id"),"author_id":("author","id"),"status_id":("status","id")}
SAFE_RID=re.compile(r"[A-Za-z0-9._-]{1,128}\Z")
TKN=re.compile(rb"[!#$%&'*+.^_\x60|~0-9A-Za-z-]+\Z")

class BadWire(ValueError):pass

def need(ok,why):
    if not ok:raise core.EvidenceError(why)

def wire(ok,why):
    if not ok:raise BadWire(why)

def sha(b):return hashlib.sha256(b).hexdigest()

def boot():return sha(Path("/proc/sys/kernel/random/boot_id").read_bytes())

def anchor():
    a=time.monotonic_ns();b=time.time_ns();c=time.monotonic_ns()
    return core.anchor(dict(mono_before_ns=a,utc_ns=b,mono_after_ns=c))

def secure_read(p,limit,private=False):
    fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
    try:
        st=os.fstat(fd)
        need(stat.S_ISREG(st.st_mode) and st.st_size<=limit,"invalid bounded input")
        if private:need(st.st_uid==os.getuid() and st.st_mode&0o077==0,"private input ownership/mode")
        with os.fdopen(fd,"rb",closefd=False) as f:raw=f.read(limit+1)
        need(len(raw)<=limit,"oversized input")
        return raw
    finally:os.close(fd)

@dataclass(frozen=True)
class Response:
    status:int
    body:bytes
    rid:str|None
    framing:str
    content_type:str|None

def header_fields(lines):
    h={}
    for line in lines:
        wire(b":" in line and not line.startswith((b" ",b"\t")),"bad header")
        k,v=line.split(b":",1);wire(TKN.fullmatch(k) is not None,"bad header name")
        v=v.strip(b" \t");wire(all(x==9 or 32<=x<=126 for x in v),"bad header value")
        h.setdefault(k.lower(),[]).append(v)
    return h

def one(h,k):
    vs=h.get(k,[]);wire(len(vs)<=1,"duplicate singleton header")
    return vs[0] if vs else None

def parse_response(raw:bytes,eof=False):
    """Pure bounded framing; no retry/redirect/decompression. None=incomplete."""
    wire(len(raw)<=MAX_WIRE,"wire too large")
    end=raw.find(b"\r\n\r\n")
    if end<0:
        wire(not eof and len(raw)<=MAX_HEAD,"incomplete header")
        return None
    wire(end<=MAX_HEAD,"header too large")
    ls=raw[:end].split(b"\r\n")
    m=re.fullmatch(rb"HTTP/1\.1 ([2-5][0-9]{2})(?: [\x20-\x7e]*)?",ls[0])
    wire(m is not None,"unsupported HTTP status/protocol")
    status=int(m.group(1));h=header_fields(ls[1:])
    cl,te,enc,rid,ct=(one(h,k) for k in (b"content-length",b"transfer-encoding",b"content-encoding",b"x-request-id",b"content-type"))
    wire(enc is None or enc.lower()==b"identity","compressed response")
    wire(not(cl is not None and te is not None),"ambiguous response framing")
    if rid is not None:
        rid=rid.decode("ascii");wire(SAFE_RID.fullmatch(rid) is not None,"unsafe request id")
    body=raw[end+4:]
    def done(b,f):
        wire(len(b)<=MAX_BODY,"body too large")
        return Response(status,b,rid,f,ct.decode("ascii") if ct else None)
    if status in (204,304):
        wire(not body and te is None and (cl in (None,b"0") or status==304),"body forbidden")
        return done(b"","none")
    if cl is not None:
        wire(re.fullmatch(rb"[0-9]{1,10}",cl) is not None,"invalid content length")
        n=int(cl);wire(n<=MAX_BODY and len(body)<=n,"content length bound")
        if len(body)!=n:
            wire(not eof,"truncated content length");return None
        return done(body,"content-length")
    if te is not None:
        wire(te.lower()==b"chunked","unsupported transfer encoding")
        pos=0;out=bytearray()
        while True:
            e=body.find(b"\r\n",pos)
            if e<0:
                wire(not eof and len(body)-pos<=32,"incomplete chunk size");return None
            token=body[pos:e];wire(re.fullmatch(rb"[0-9a-fA-F]{1,8}",token) is not None,"unsupported chunk size/extension")
            n=int(token,16);pos=e+2
            if n==0:
                if body[pos:pos+2]==b"\r\n":
                    terminal=pos+2
                else:
                    trailer=body.find(b"\r\n\r\n",pos)
                    if trailer<0:
                        wire(not eof and len(body)-pos<=8192,"incomplete chunk trailers");return None
                    wire(trailer-pos<=8192,"oversized trailers")
                    th=header_fields(body[pos:trailer].split(b"\r\n"))
                    wire(not {b"content-length",b"transfer-encoding",b"x-request-id"}&set(th),"forbidden trailers")
                    terminal=trailer+4
                wire(terminal==len(body),"extra response bytes")
                return done(bytes(out),"chunked")
            wire(len(out)+n<=MAX_BODY,"body too large")
            if len(body)<pos+n+2:
                wire(not eof,"truncated chunk");return None
            wire(body[pos+n:pos+n+2]==b"\r\n","chunk terminator")
            out.extend(body[pos:pos+n]);pos+=n+2
    # Every request explicitly asks Connection: close. EOF framing scores only
    # after actual EOF, never merely due to a read timeout.
    if len(body)>MAX_BODY:raise BadWire("body too large")
    return done(body,"eof") if eof else None

def checks(res,cfg):
    if cfg["probe"]=="demo_exact":
        return {"body_exact":res.body==b"hello from mock upstream\n"}
    expect=cfg["expected"]
    result={k:False for k in FIELDS}
    if res.status!=200 or res.content_type is None or res.content_type.split(";",1)[0].strip().lower()!="application/json":
        return result
    try:
        issue=core.strict_json(res.body.decode("utf-8"))["issue"]
        for k,path in FIELDS.items():
            v=issue
            for q in path:v=v[q]
            result[k]=type(v) is type(expect[k]) and v==expect[k]
    except (KeyError,TypeError,ValueError,UnicodeError,RecursionError):
        return {k:False for k in FIELDS}
    return result

def route_proof(cfg,raw,ipv6,inet6,netns,uid):
    """Pure route validation using V10 eligibility boundaries; external Docker proof mandatory."""
    need(uid==65532 and uid==cfg["uid"] and sha(netns.encode())==cfg["netns_sha256"],"wrong worker identity")
    target=ipaddress.IPv4Address(cfg["target_ipv4"]);net=ipaddress.IPv4Network(cfg["subnet"],strict=True)
    need(target in net and target not in (net.network_address,net.broadcast_address),"target outside locked subnet")
    ranges=[ipaddress.IPv4Network(v) for v in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16")]
    lines=raw.splitlines()
    need(net.prefixlen>=16 and any(net.subnet_of(x) for x in ranges) and bool(lines) and lines[0].split()[:8]==["Iface","Destination","Gateway","Flags","RefCnt","Use","Metric","Mask"],"not private IPv4 bridge")
    connected=0
    def ip4(v):
        need(re.fullmatch(r"[0-9A-Fa-f]{8}",v) is not None,"bad route")
        return ipaddress.IPv4Address(int.from_bytes(bytes.fromhex(v),"little"))
    for line in lines[1:]:
        q=line.split();need(len(q)>=8 and re.fullmatch(r"[0-9A-Fa-f]{4,8}",q[3]) is not None,"bad route table")
        dst,gw,mask=map(ip4,(q[1],q[2],q[7]));flags=int(q[3],16);n=ipaddress.IPv4Network(f"{dst}/{mask}",strict=True)
        if flags&1 and not flags&0x200:
            need(int(gw)==0 and ((q[0]==cfg["interface"] and n.subnet_of(net)) or (q[0]=="lo" and n.subnet_of(ipaddress.IPv4Network("127.0.0.0/8")))),"unexpected/default/external route")
            if q[0]==cfg["interface"] and n==net:connected+=1
    need(connected==1,"ambiguous isolated route")
    for line in ipv6.splitlines():
        q=line.split();need(len(q)==10 and all(re.fullmatch(r"[0-9a-fA-F]+",v) for v in q[:9]) and all(len(q[i])==32 for i in (0,2,4)),"invalid IPv6 route")
        if int(q[8],16)&1 and not int(q[8],16)&0x200:need(q[-1]=="lo","eligible non-loopback IPv6 route")
    for line in inet6.splitlines():
        q=line.split();need(len(q)==6 and re.fullmatch(r"[0-9a-fA-F]{32}",q[0]) is not None and q[-1]=="lo" and ipaddress.IPv6Address(int(q[0],16)).is_loopback,"non-loopback IPv6 address")
    return True

def current_routes(c):
    return route_proof(c,Path("/proc/net/route").read_text(),Path("/proc/net/ipv6_route").read_text(),
                       Path("/proc/net/if_inet6").read_text(),os.readlink("/proc/self/ns/net"),os.getuid())

def validate_cfg(c):
    core.exact(c,("schema","probe","target_ipv4","subnet","interface","uid","netns_sha256","isolation_sha256",
                  "port","authority","path","expected","run_id","slots","max_start_lateness_ns",
                  "max_deadline_dispatch_lateness_ns","max_cancel_ack_lateness_ns","max_utc_shift_ns",
                  "operation_kind","operation_assertions"),"adapter config")
    need(c["schema"]==1 and type(c["schema"]) is int and c["probe"] in ("business_read","demo_exact"),"config schema/probe")
    ip=ipaddress.IPv4Address(c["target_ipv4"]);need(str(ip)==c["target_ipv4"],"numeric IPv4")
    need(type(c["port"]) is int and c["port"] in (3000,8080),"unapproved service port")
    need(type(c["uid"]) is int and c["uid"]==65532 and core.hex64(c["netns_sha256"]) and core.hex64(c["isolation_sha256"]),"worker proof")
    need(type(c["interface"]) is str and re.fullmatch(r"eth[0-9]{1,3}",c["interface"]) is not None,"isolated interface")
    if c["probe"]=="business_read":
        need(re.fullmatch(r"a31-[a-f0-9]{16}\.test:3000",c["authority"]) is not None,"logical business host")
        need(re.fullmatch(r"/issues/[1-9][0-9]{0,9}\.json",c["path"]) is not None,"only known ticket GET")
        core.exact(c["expected"],FIELDS,"business projection")
        for k in ("id","project_id","author_id","status_id"):need(type(c["expected"][k]) is int and c["expected"][k]>0,"expected numeric ID")
        need(c["path"]==f"/issues/{c['expected']['id']}.json","seed ID/path mismatch")
        for k in ("subject","description"):need(type(c["expected"][k]) is str and len(c["expected"][k])<=16384,"fixed synthetic field")
    else:
        need(c["path"]=="/api/hello" and c["port"]==8080 and c["expected"]=={} and re.fullmatch(r"[a-z0-9.-]{1,100}(?::8080)?",c["authority"]) is not None,"demo scope")
    return c

def request_bytes(cfg,auth):
    hdr=[f"GET {cfg['path']} HTTP/1.1",f"Host: {cfg['authority']}","Connection: close","Accept-Encoding: identity",
         "Accept: application/json" if cfg["probe"]=="business_read" else "Accept: text/plain"]
    if cfg["probe"]=="business_read":
        core.exact(auth,("login","password"),"synthetic credential")
        need(all(type(auth[k]) is str and 0<len(auth[k])<=256 and all(32<=ord(ch)<=126 for ch in auth[k]) for k in auth) and ":" not in auth["login"],"credential format")
        hdr.append("Authorization: Basic "+base64.b64encode((auth["login"]+":"+auth["password"]).encode("ascii")).decode("ascii"))
    else:need(auth is None,"demo auth forbidden")
    return ("\r\n".join(hdr)+"\r\n\r\n").encode("ascii")

class Journal:
    def __init__(self,path):
        self.f=open(path,"x",encoding="utf-8");os.fchmod(self.f.fileno(),0o600);self.cursor=0
    def append(self,row):
        self.f.write(json.dumps(row,sort_keys=True,allow_nan=False,separators=(",",":"))+"\n")
        self.f.flush();os.fsync(self.f.fileno())
    def drain(self,scheduler):
        rows=scheduler.events_since(self.cursor)
        for row in rows:self.append(row);self.cursor+=1
    def close(self):self.f.close()

@dataclass
class Pending:
    slot:int
    deadline:int
    sock:object
    sent:int=0
    connecting:bool=True
    buf:bytearray|None=None
    peer_verified:bool=False

class Driver:
    """One thread; independent nonblocking sockets, exact absolute deadline."""
    def __init__(self,cfg,plan,req,out,*,clock=time.monotonic_ns,selector=None,socket_factory=None):
        self.cfg=cfg;self.p=plan;self.s=core.FixedScheduler(plan);self.req=req;self.clock=clock
        self.sel=selector if selector is not None else selectors.DefaultSelector()
        self.make=socket_factory if socket_factory is not None else lambda:socket.socket(socket.AF_INET,socket.SOCK_STREAM|socket.SOCK_NONBLOCK)
        self.active={};self.next_slot=0;self.clean=True
        self.events=Journal(out/"journal.jsonl");self.transport=Journal(out/"transport.jsonl")
        self.opbuf=bytearray();self.opdone=False
    def drain(self):
        rows=self.s.events_since(self.events.cursor)
        for r in rows:
            if r["event"] in ("start","miss"):self.next_slot=r["slot"]+1
        self.events.drain(self.s)
    def close_socket(self,p):
        try:self.sel.unregister(p.sock)
        except KeyError:pass
        except Exception:self.clean=False
        try:p.sock.close();ok=p.sock.fileno()==-1
        except Exception:ok=False
        self.clean=self.clean and ok
        return ok
    def finish(self,p,res=None,reason=None):
        # Timer wins if observation (including assertions) crosses planned deadline.
        projection=checks(res,self.cfg) if res is not None else None
        missing_rid=res is not None and self.cfg["probe"]=="business_read" and res.rid is None
        now=self.clock()
        if now>=p.deadline:
            self.expire(now);return
        ok=self.close_socket(p);self.active.pop(p.slot,None)
        status=res.status if res else None
        kind="response" if res is not None and ok and not missing_rid else ("transport_error" if ok and not missing_rid else "adapter_error")
        if missing_rid:reason="missing_response_request_id"
        self.s.result(p.slot,now,kind=kind,http_status=status,instance=None,
                      assertions=projection if kind=="response" else None,body_sha256=sha(res.body) if kind=="response" else None)
        self.transport.append(dict(slot=p.slot,request_id=self.p.request_id(p.slot),event="complete",at_ns=now,
             response_rid=res.rid if res else None,http_status=status,framing=res.framing if res else None,
             body_bytes=len(res.body) if res else None,body_sha256=sha(res.body) if res else None,
             kind=kind,closed=ok,peer_verified=p.peer_verified,reason=reason))
        self.drain()
    def expire(self,now):
        action=self.s.poll(now)
        for slot in action["cancel"]:
            p=self.active.pop(slot,None);need(p is not None,"missing owned socket")
            at=self.clock();self.s.cancel_begin(slot,at)
            ok=self.close_socket(p);end=self.clock();self.s.cancel_ack(slot,end,closed=ok)
            self.transport.append(dict(slot=slot,request_id=self.p.request_id(slot),event="cancel",
                 deadline_ns=p.deadline,invoked_ns=at,ack_ns=end,closed=ok,peer_verified=p.peer_verified))
        self.drain()
        return action["launch"]
    def launch(self,item):
        # No network operation before exact actual start is registered.
        slot=item["slot"];sock=self.make()
        try:sock.setblocking(False)
        except BaseException:sock.close();raise
        now=self.clock()
        if now>=self.p.launch_limit(slot):
            sock.close();need(sock.fileno()==-1,"unstarted owned socket close");self.expire(now);return
        self.s.start(slot,now);p=Pending(slot,item["deadline_ns"],sock,buf=bytearray());self.active[slot]=p
        try:rc=sock.connect_ex((self.cfg["target_ipv4"],self.cfg["port"]))
        except OSError:rc=-1
        self.transport.append(dict(slot=slot,request_id=item["request_id"],event="dispatch",at_ns=now,deadline_ns=p.deadline))
        self.drain()
        if rc not in (0,errno.EINPROGRESS,errno.EWOULDBLOCK,errno.EALREADY):self.finish(p,reason="connect");return
        p.connecting=rc!=0
        try:self.sel.register(sock,selectors.EVENT_WRITE,p)
        except OSError:self.finish(p,reason="selector_registration")
    def service(self,p,mask):
        if p.slot not in self.active:return
        if self.clock()>=p.deadline:self.expire(self.clock());return
        try:
            if mask&selectors.EVENT_WRITE:
                if p.connecting:
                    if p.sock.getsockopt(socket.SOL_SOCKET,socket.SO_ERROR):self.finish(p,reason="connect");return
                    p.connecting=False
                peer=p.sock.getpeername()
                need(peer== (self.cfg["target_ipv4"],self.cfg["port"]),"actual peer differs from fixed endpoint")
                p.peer_verified=True
                n=p.sock.send(self.req[p.sent:])
                if n<=0:self.finish(p,reason="zero_send");return
                p.sent+=n
                if p.sent==len(self.req):self.sel.modify(p.sock,selectors.EVENT_READ,p)
            elif mask&selectors.EVENT_READ:
                chunk=p.sock.recv(MAX_READ);p.buf.extend(chunk)
                res=parse_response(bytes(p.buf),not chunk)
                if res is not None:self.finish(p,res)
        except BlockingIOError:return
        except (OSError,BadWire):self.finish(p,reason="incomplete_or_invalid_transport")
    def control(self,raw):
        # Envelope receipt, not exact outer action timestamp; no action execution.
        e=core.strict_json(raw.decode("utf-8"))
        if e.get("event")=="operation_begin":
            core.exact(e,("event",),"operation begin");self.s.operation_begin(self.clock())
        elif e.get("event")=="operation_end":
            core.exact(e,("event","checks"),"operation end");self.s.operation_end(self.clock(),e["checks"]);self.opdone=True
        else:raise core.EvidenceError("unknown control event")
        self.drain();print(json.dumps({"accepted":e["event"],"scope":"sampler envelope only"}),flush=True)
    def run(self):
        controlled=self.p.raw["operation_kind"]!="none"
        fixed_end=self.p.schedule_end
        try:
            if controlled:
                os.set_blocking(0,False);self.sel.register(0,selectors.EVENT_READ,None)
            while True:
                now=self.clock();due=self.expire(now)
                if due:self.launch(due[0])
                now=self.clock()
                if now>=fixed_end and not self.active:break
                wakes=[p.deadline for p in self.active.values()]
                if self.next_slot<self.p.raw["slots"]:wakes.append(self.p.scheduled(self.next_slot))
                if now<fixed_end:wakes.append(fixed_end)
                need(bool(wakes),"invalid scheduler wake")
                ready=self.sel.select(max(0,(min(wakes)-now)/NS))
                if not ready:continue
                # One bounded callback, then reconsider all absolute deadlines.
                key,mask=ready[0]
                if key.data is None:
                    chunk=os.read(0,4096)
                    if not chunk:
                        self.sel.unregister(0)
                    else:
                        self.opbuf.extend(chunk);need(len(self.opbuf)<=8192,"control input too large")
                        while b"\n" in self.opbuf:
                            line,_,tail=self.opbuf.partition(b"\n");self.opbuf=bytearray(tail)
                            self.control(bytes(line))
                else:self.service(key.data,mask)
            need(not self.active and self.clean,"owned socket closure unproved")
            end=anchor();self.s.seal(self.clock(),end,all_owned_requests_settled=True,boot_sha256=boot())
            self.drain()
            return core.analyze(self.p,self.s.events)
        finally:
            for p in list(self.active.values()):
                ok=self.close_socket(p)
                # Failure path only, never fabricate a planned deadline/result.
                try:self.transport.append(dict(slot=p.slot,request_id=self.p.request_id(p.slot),event="abort_cleanup",closed=ok,at_ns=self.clock()))
                except OSError:pass
            self.active.clear();self.sel.close();self.events.close();self.transport.close()

def verify_transport_receipts(plan, report, receipts):
    """Pure exact one-to-one evidence link. No socket or host reads."""
    rows=report["slots"]
    need(len(rows)==plan.raw["slots"] and type(receipts) is list
         and len(receipts)<=2*len(rows),"transport receipt count")
    by_slot={}; last=-1
    fields={
        "dispatch":{"event","slot","request_id","at_ns","deadline_ns"},
        "complete":{"event","slot","request_id","at_ns","response_rid","http_status",
             "framing","body_bytes","body_sha256","kind","closed","peer_verified","reason"},
        "cancel":{"event","slot","request_id","deadline_ns","invoked_ns","ack_ns","closed","peer_verified"},
    }
    for e in receipts:
        need(type(e) is dict and type(e.get("event")) is str and e["event"] in fields,"unknown/incomplete transport event")
        kind=e["event"];core.exact(e,fields[kind],"transport receipt")
        i=e["slot"];need(type(i) is int and 0<=i<len(rows) and e["request_id"]==plan.request_id(i),"transport slot/request identity")
        seq=by_slot.setdefault(i,[])
        need(not seq if kind=="dispatch" else [x["event"] for x in seq]==["dispatch"],"duplicate/out-of-order transport event")
        at=e["ack_ns"] if kind=="cancel" else e["at_ns"]
        need(core.natural(at) and at>=last,"transport monotonic order");last=at
        seq.append(e)
    counts=dict(dispatched=0,completed=0,cancelled=0)
    empty_sha=sha(b"")
    for i,row in enumerate(rows):
        seq=by_slot.get(i,[])
        need(row["slot"]==i and row["request_id"]==plan.request_id(i),"core row identity")
        if row["start_ns"] is None:
            need(not seq,"transport without scored actual start")
            continue
        need(len(seq)==2 and seq[0]["event"]=="dispatch" and seq[0]["at_ns"]==row["start_ns"] and core.natural(seq[0]["deadline_ns"]) and seq[0]["deadline_ns"]==plan.deadline(i),"actual dispatch receipt mismatch")
        counts["dispatched"]+=1
        e=seq[1]
        need(type(e["closed"]) is bool and type(e["peer_verified"]) is bool,"transport close/peer type")
        if e["event"]=="cancel":
            ack=row["cancel"]
            need(row["result"] is None and row["deadline_event_ns"] is not None and type(ack) is dict
                 and core.natural(e["invoked_ns"]) and core.natural(e["ack_ns"])
                 and core.natural(e["deadline_ns"]) and e["deadline_ns"]==plan.deadline(i)
                 and e["invoked_ns"]==row["cancel_begin_ns"] and e["ack_ns"]==ack["at_ns"]
                 and e["closed"] is ack["closed"]
                 and e["deadline_ns"]<=row["deadline_event_ns"]<=e["invoked_ns"]<=e["ack_ns"],
                 "actual cancel receipt mismatch")
            counts["cancelled"]+=1
        else:
            x=row["result"]
            need(e["event"]=="complete" and type(x) is dict and row["deadline_event_ns"] is None and row["cancel"] is None
                 and e["at_ns"]==x["at_ns"] and e["kind"]==x["kind"] and e["http_status"]==x["http_status"]
                 and x["instance"] is None,"actual completion receipt mismatch")
            need(e["response_rid"] is None or type(e["response_rid"]) is str and SAFE_RID.fullmatch(e["response_rid"]) is not None,"unsafe transport RID")
            need(e["reason"] in (None,"connect","selector_registration","zero_send","incomplete_or_invalid_transport","missing_response_request_id"),"unknown transport reason")
            complete_meta=(e["framing"] is not None)
            if complete_meta:
                need(e["framing"] in ("content-length","chunked","eof","none")
                     and type(e["body_bytes"]) is int and 0<=e["body_bytes"]<=MAX_BODY
                     and core.hex64(e["body_sha256"]) and type(e["http_status"]) is int
                     and e["peer_verified"],"invalid completed body receipt")
                # Cross-check parser invariants, without pretending the core
                # digest can reconstruct arbitrary HTTP wire framing/length.
                n,digest,framing,status=e["body_bytes"],e["body_sha256"],e["framing"],e["http_status"]
                need((n==0)==(digest==empty_sha),"body length contradicts empty-body digest")
                need((framing=="none")== (status in (204,304))
                     and (framing!="none" or n==0),"bodyless HTTP status/framing mismatch")
                need(digest!=core.DEMO_SHA or n==len(b"hello from mock upstream\n"),
                     "known demo digest requires exact demo byte length")
            else:
                need(e["body_bytes"] is None and e["body_sha256"] is None and e["response_rid"] is None and e["http_status"] is None,"partial transport claims full response")
            if x["kind"]=="response":
                need(complete_meta and e["closed"] and e["peer_verified"] and e["reason"] is None
                     and e["body_sha256"]==x["body_sha256"]
                     and (plan.raw["probe"]!="business_read" or e["response_rid"] is not None),
                     "scored complete response receipt mismatch")
            elif x["kind"]=="transport_error":
                need(not complete_meta and e["closed"] and x["body_sha256"] is None and e["reason"] is not None,"transport error receipt mismatch")
            else:
                need(x["kind"]=="adapter_error" and x["body_sha256"] is None and
                     (not e["closed"] or (complete_meta and plan.raw["probe"]=="business_read" and e["response_rid"] is None and e["reason"]=="missing_response_request_id")),"adapter error receipt mismatch")
            counts["completed"]+=1
    need(counts["dispatched"]==counts["completed"]+counts["cancelled"],"unsettled transport receipt")
    return counts

def write_json(path,row):
    with open(path,"x",encoding="utf-8") as f:
        os.fchmod(f.fileno(),0o600);json.dump(row,f,sort_keys=True,indent=2,allow_nan=False);f.write("\n");f.flush();os.fsync(f.fileno())

def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--authorized-isolated-fixture",action="store_true",required=True)
    p.add_argument("--config",type=Path,required=True);p.add_argument("--config-sha256",required=True)
    p.add_argument("--isolation-receipt",type=Path,required=True)
    p.add_argument("--auth-file",type=Path);p.add_argument("--out",type=Path,required=True)
    a=p.parse_args(argv)
    try:
        need(sha(Path(core.__file__).read_bytes())==CORE_SHA,"core bytes changed")
        raw=secure_read(a.config,131072,True);need(sha(raw)==a.config_sha256,"config lock")
        c=validate_cfg(core.strict_json(raw.decode("utf-8")))
        iso=secure_read(a.isolation_receipt,131072,True);need(sha(iso)==c["isolation_sha256"],"isolation receipt lock")
        record=core.strict_json(iso.decode("utf-8"))
        core.exact(record,("schema","verified","network_internal","no_published_ports","worker_no_docker_socket","target_ipv4","subnet","worker_netns_sha256","run_id"),"external isolation receipt")
        need(type(record["schema"]) is int and all(record[k] is True for k in ("verified","network_internal","no_published_ports","worker_no_docker_socket"))
             and record==dict(schema=1,verified=True,network_internal=True,no_published_ports=True,worker_no_docker_socket=True,
                          target_ipv4=c["target_ipv4"],subnet=c["subnet"],worker_netns_sha256=c["netns_sha256"],run_id=c["run_id"]),"external isolation receipt scope")
        need(not any(Path(x).exists() for x in ("/run/docker.sock","/var/run/docker.sock")),"docker socket visible")
        current_routes(c)
        auth=core.strict_json(secure_read(a.auth_file,8192,True).decode("utf-8")) if a.auth_file is not None else None
        req=request_bytes(c,auth)
        need(not a.out.exists() and a.out.parent.resolve()==a.out.parent and a.out.parent.stat().st_uid==os.getuid() and a.out.parent.stat().st_mode&0o077==0,"fresh private output directory required")
        a.out.mkdir(mode=0o700)
        write_json(a.out/"preflight.json",dict(config_sha256=sha(raw),isolation_sha256=sha(iso),core_sha256=CORE_SHA,
                     boot_sha256=boot(),netns_sha256=sha(os.readlink("/proc/self/ns/net").encode()),uid=os.getuid(),
                     actual_internal_routes_verified=True,external_topology_receipt_required=True))
        start=anchor()
        plan=core.Plan.parse(dict(schema=1,run_id=c["run_id"],probe=c["probe"],probe_lock_sha256=sha(raw),boot_sha256=boot(),
             t0_ns=start["mono_after_ns"]+200_000_000, slots=c["slots"],period_ns=NS,deadline_ns=5*NS,
             max_start_lateness_ns=c["max_start_lateness_ns"],max_deadline_dispatch_lateness_ns=c["max_deadline_dispatch_lateness_ns"],
             max_cancel_ack_lateness_ns=c["max_cancel_ack_lateness_ns"],max_utc_shift_ns=c["max_utc_shift_ns"],
             utc_anchor=start,assertions=["body_exact"] if c["probe"]=="demo_exact" else list(FIELDS),
             instance_aliases=[],operation_kind=c["operation_kind"],operation_assertions=c["operation_assertions"]))
        write_json(a.out/"plan.json",plan.to_dict())
        signal.signal(signal.SIGTERM,lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
        result=Driver(c,plan,req,a.out).run()
        current_routes(c)
        need(boot()==plan.raw["boot_sha256"],"worker boot changed")
        write_json(a.out/"postflight.json",dict(boot_sha256=boot(),netns_sha256=sha(os.readlink("/proc/self/ns/net").encode()),uid=os.getuid(),actual_internal_routes_verified=True))
        pb=secure_read(a.out/"plan.json",131072,True); jb=secure_read(a.out/"journal.jsonl",core.MAX_BYTES,True)
        locked=core.Plan.parse(core.strict_json(pb.decode("utf-8")))
        need(locked.to_dict()==plan.to_dict(),"written plan differs")
        replay=core.analyze(locked,[core.strict_json(x) for x in jb.decode("utf-8").splitlines()])
        need(replay==result,"written journal replay differs")
        tb=secure_read(a.out/"transport.jsonl",core.MAX_BYTES,True)
        verified=verify_transport_receipts(locked,replay,[core.strict_json(x) for x in tb.decode("utf-8").splitlines()])
        result.update(plan_sha256=sha(pb),journal_sha256=sha(jb),
                      transport_sha256=sha(tb),transport_receipt_replay=verified,
                      operation_scope="sampler control envelope only; actual outer action receipt separate")
        write_json(a.out/"report.json",result)
        print(json.dumps({"evidence_complete":result["evidence_complete"],"release_gate_passed":False},sort_keys=True),flush=True)
        return 0 if result["evidence_complete"] else 2
    except (OSError,ValueError,TypeError,KeyError,AttributeError,RecursionError,KeyboardInterrupt):
        print('{"evidence_complete":false,"release_gate_passed":false,"error":"adapter_incomplete"}',file=sys.stderr)
        return 1

if __name__=="__main__":raise SystemExit(main())
