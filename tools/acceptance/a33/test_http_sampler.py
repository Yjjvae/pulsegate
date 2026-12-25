"""Pure scripted socket/selector tests; no real socket, network, Docker or clock waits."""
import copy,errno,json,selectors,tempfile,unittest
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path
import http_sampler as h
import fixed_sampler as c

T=10*c.NS
DEMO=b"hello from mock upstream\n"
BUS={"id":11,"subject":"synthetic subject","description":"synthetic description","project_id":2,"author_id":3,"status_id":4}
def config(probe="demo_exact"):
    return dict(schema=1,probe=probe,target_ipv4="172.30.0.2",subnet="172.30.0.0/24",
        interface="eth0",uid=65532,netns_sha256=h.sha(b"net:[synthetic]"),isolation_sha256="a"*64,
        port=8080,authority="a31-0123456789abcdef.test:3000" if probe=="business_read" else "demo.test:8080",
        path="/issues/11.json" if probe=="business_read" else "/api/hello",
        expected=copy.deepcopy(BUS) if probe=="business_read" else {},
        run_id="synthetic",slots=3,max_start_lateness_ns=100_000_000,
        max_deadline_dispatch_lateness_ns=100_000_000,max_cancel_ack_lateness_ns=c.NS,max_utc_shift_ns=100_000_000,
        operation_kind="none",operation_assertions=[])
def plan(cfg):
    return c.Plan.parse(dict(schema=1,run_id=cfg["run_id"],probe=cfg["probe"],probe_lock_sha256="a"*64,
       boot_sha256="b"*64,t0_ns=T,slots=3,period_ns=c.NS,deadline_ns=5*c.NS,
       max_start_lateness_ns=100_000_000,max_deadline_dispatch_lateness_ns=100_000_000,
       max_cancel_ack_lateness_ns=c.NS,max_utc_shift_ns=100_000_000,
       utc_anchor=dict(mono_before_ns=T-100000,utc_ns=T-99999+1_800_000_000*c.NS,mono_after_ns=T-99998),
       assertions=["body_exact"] if cfg["probe"]=="demo_exact" else list(h.FIELDS),instance_aliases=[],
       operation_kind="none",operation_assertions=[]))
def cl(body,rid=b"12"):
    return b"HTTP/1.1 200 OK\r\nContent-Length: "+str(len(body)).encode()+b"\r\nContent-Type: application/json\r\n"+(b"X-Request-Id: "+rid+b"\r\n" if rid is not None else b"")+b"\r\n"+body
class Parser(unittest.TestCase):
    def test_exact_cl_fragmented(self):
        raw=cl(DEMO);self.assertIsNone(h.parse_response(raw[:-1]))
        res=h.parse_response(raw);self.assertEqual(res.body,DEMO);self.assertEqual(res.rid,"12")
        self.assertTrue(h.checks(res,config())["body_exact"])
    def test_chunked_and_trailer(self):
        raw=b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nX-Request-Id: 1\r\n\r\n3\r\nabc\r\n2\r\nde\r\n0\r\nX-Test: yes\r\n\r\n"
        for n in range(len(raw)):self.assertIsNone(h.parse_response(raw[:n]))
        self.assertEqual(h.parse_response(raw).body,b"abcde")
        self.assertEqual(h.parse_response(raw).framing,"chunked")
    def test_eof_only_complete_at_eof(self):
        raw=b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\nabc"
        self.assertIsNone(h.parse_response(raw));self.assertEqual(h.parse_response(raw,True).body,b"abc")
    def test_ambiguous_truncated_extra_and_duplicate_rid(self):
        cases=[cl(b"abc")[:-1],cl(b"abc")+b"x",b"HTTP/1.1 200 OK\r\nContent-Length: 1\r\nTransfer-Encoding: chunked\r\n\r\n",
         b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n2\r\na",b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\nX-Request-Id: 1\r\nX-Request-Id: 2\r\n\r\n",
         b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\nContent-Encoding: gzip\r\n\r\n"]
        for raw in cases:
            with self.subTest(raw=raw[:40]),self.assertRaises(h.BadWire):h.parse_response(raw,True)
    def test_oversized_header_body_and_bad_chunks(self):
        for raw in (b"x"*(h.MAX_HEAD+1),b"HTTP/1.1 200 OK\r\nContent-Length: 123456789\r\n\r\n",b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n1;ext\r\na\r\n0\r\n\r\n"):
            with self.assertRaises(h.BadWire):h.parse_response(raw)
    def test_business_exact_projection_type(self):
        cfg=config("business_read")
        data={"issue":{"id":11,"subject":BUS["subject"],"description":BUS["description"],"project":{"id":2},"author":{"id":3},"status":{"id":4}}}
        self.assertTrue(all(h.checks(h.parse_response(cl(json.dumps(data).encode())),cfg).values()))
        data["issue"]["id"]=True;self.assertFalse(h.checks(h.parse_response(cl(json.dumps(data).encode())),cfg)["id"])
    def test_302_no_follow_and_non200(self):
        res=h.parse_response(b"HTTP/1.1 302 Found\r\nContent-Length: 0\r\nLocation: http://example.invalid/\r\n\r\n")
        self.assertEqual(res.status,302)
    def test_scope_route_and_auth(self):
        cfg=h.validate_cfg(config("business_read"));req=h.request_bytes(cfg,{"login":"fixture","password":"synthetic"})
        self.assertIn(b"GET /issues/11.json",req);self.assertIn(b"Connection: close",req)
        self.assertNotIn(b"Cookie:",req)
        bad=copy.deepcopy(cfg);bad["path"]="/login"
        with self.assertRaises(c.EvidenceError):h.validate_cfg(bad)
        route="Iface Destination Gateway Flags RefCnt Use Metric Mask\neth0 00001EAC 00000000 0001 0 0 0 00FFFFFF\n"
        self.assertTrue(h.route_proof(cfg,route,"","","net:[synthetic]",65532))
        for bad in (route+"eth0 00000000 01001EAC 0003 0 0 0 00000000\n",route.replace("eth0","eth9")):
            with self.assertRaises(c.EvidenceError):h.route_proof(cfg,bad,"","","net:[synthetic]",65532)
class Clock:
    def __init__(self):self.n=T
    def __call__(self):return self.n
class Sock:
    def __init__(self,*chunks,peer=("172.30.0.2",8080)):self.chunks=list(chunks);self.peer=peer;self.closed=False;self.connects=0;self.writes=[]
    def setblocking(self,v):self.blocking=v
    def connect_ex(self,peer):self.connects+=1;return errno.EINPROGRESS
    def getsockopt(self,*a):return 0
    def getpeername(self):return self.peer
    def send(self,data):self.writes.append(data);return len(data)
    def recv(self,n):return self.chunks.pop(0)
    def close(self):self.closed=True
    def fileno(self):return -1 if self.closed else 99
class Sel:
    def __init__(self):self.d={}
    def register(self,s,m,p):self.d[s]=(m,p)
    def modify(self,s,m,p):self.d[s]=(m,p)
    def unregister(self,s):self.d.pop(s)
    def close(self):pass
class EventSelector(Sel):
    def __init__(self,clock):super().__init__();self.clock=clock
    def select(self,timeout):
        target=self.clock.n+round(timeout*c.NS)
        when=[]
        for sock,(mask,p) in self.d.items():
            at=self.clock.n if mask==selectors.EVENT_WRITE else sock.read_at
            when.append((max(at,self.clock.n),sock,mask,p))
        if not when or min(x[0] for x in when)>target:
            self.clock.n=target;return []
        earliest=min(x[0] for x in when)
        self.clock.n=earliest
        return [(SimpleNamespace(data=p),mask) for at,sock,mask,p in when if at==earliest]

class DriverPure(unittest.TestCase):
    def create(self,folder,cfg,socks,clock):
        return h.Driver(cfg,plan(cfg),h.request_bytes(cfg,{"login":"fixture","password":"test"} if cfg["probe"]=="business_read" else None),Path(folder),clock=clock,selector=Sel(),socket_factory=lambda:socks.pop(0))
    def test_overlap_out_of_order_absolute_cancel_no_retry(self):
        first=Sock();second=Sock(cl(DEMO));third=Sock(cl(DEMO))
        clk=Clock();cfg=config()
        with tempfile.TemporaryDirectory() as root:
            d=self.create(root,cfg,[first,second,third],clk)
            d.launch(d.expire(clk())[0]);d.service(d.active[0],selectors.EVENT_WRITE)
            clk.n=T+c.NS;d.launch(d.expire(clk())[0]);d.service(d.active[1],selectors.EVENT_WRITE)
            clk.n+=100000;d.service(d.active[1],selectors.EVENT_READ)
            clk.n=T+2*c.NS;d.launch(d.expire(clk())[0]);d.service(d.active[2],selectors.EVENT_WRITE)
            clk.n+=100000;d.service(d.active[2],selectors.EVENT_READ)
            self.assertFalse(first.closed)
            clk.n=T+5*c.NS;d.expire(clk());self.assertTrue(first.closed)
            self.assertEqual(first.connects,1);self.assertEqual(second.connects,1)
            e=d.s.events;self.assertEqual([x["slot"] for x in e if x["event"]=="result"],[1,2])
            self.assertEqual([x["event"] for x in e if x.get("slot")==0],["start","deadline","cancel_begin","cancel_ack"])
            self.assertEqual([x["at_ns"] for x in e if x.get("slot")==0 and x["event"]=="deadline"],[T+5*c.NS])
            d.events.close();d.transport.close()
    def test_late_ready_is_cancelled_without_recv_or_success(self):
        clk=Clock();s=Sock(cl(DEMO))
        with tempfile.TemporaryDirectory() as root:
            d=self.create(root,config(),[s],clk);d.launch(d.expire(clk())[0]);d.service(d.active[0],selectors.EVENT_WRITE)
            clk.n=T+5*c.NS
            d.service(d.active[0],selectors.EVENT_READ);self.assertEqual(len(s.chunks),1);self.assertTrue(s.closed)
            self.assertFalse(any(x["event"]=="result" for x in d.s.events))
            d.events.close();d.transport.close()
    def test_full_driver_loop_preserves_fixed_slots_and_replays_written_journal(self):
        clk=Clock();cfg=config()
        first,second,third=Sock(),Sock(cl(DEMO)),Sock(cl(DEMO))
        first.read_at=T+6*c.NS;second.read_at=T+c.NS+100_000_000;third.read_at=T+2*c.NS+100_000_000
        socks=[first,second,third];offset=1_800_000_000*c.NS
        with tempfile.TemporaryDirectory() as root:
            d=h.Driver(cfg,plan(cfg),h.request_bytes(cfg,None),Path(root),clock=clk,
                       selector=EventSelector(clk),socket_factory=lambda:socks.pop(0))
            with patch.object(h,"boot",return_value="b"*64),patch.object(h,"anchor",side_effect=lambda:dict(mono_before_ns=clk.n,utc_ns=clk.n+offset,mono_after_ns=clk.n)):
                result=d.run()
            self.assertTrue(result["evidence_complete"],result["quality_issues"])
            self.assertEqual(result["counts"],dict(success=2,failure=1,unknown=0))
            self.assertEqual([x["start_ns"] for x in result["slots"]],[T,T+c.NS,T+2*c.NS])
            actual=[json.loads(x) for x in (Path(root)/"journal.jsonl").read_text().splitlines()]
            self.assertEqual(c.analyze(d.p,actual),result)
            receipt=[json.loads(x) for x in (Path(root)/"transport.jsonl").read_text().splitlines()]
            self.assertEqual(h.verify_transport_receipts(d.p,result,receipt),dict(dispatched=3,completed=2,cancelled=1))
            # A missing, duplicate or changed independent raw receipt cannot
            # be repaired merely by rehashing the transport file.
            complete_idx=next(i for i,e in enumerate(receipt) if e["event"]=="complete")
            cancel_idx=next(i for i,e in enumerate(receipt) if e["event"]=="cancel")
            variants=[receipt[:-1],receipt+[copy.deepcopy(receipt[-1])]]
            for idx,key,value in ((0,"request_id","other"),(0,"at_ns",T+1),
                                  (0,"deadline_ns",float(T+5*c.NS)),
                                  (complete_idx,"body_sha256","0"*64),(complete_idx,"kind","transport_error"),
                                  (complete_idx,"peer_verified",False),(complete_idx,"closed",False),
                                  (complete_idx,"body_bytes",0),(complete_idx,"framing","none"),
                                  (complete_idx,"body_bytes",len(DEMO)+1),
                                  (cancel_idx,"deadline_ns",float(T+5*c.NS)),
                                  (cancel_idx,"ack_ns",T+5*c.NS+1),(cancel_idx,"closed",False)):
                rr=copy.deepcopy(receipt);rr[idx][key]=value;variants.append(rr)
            for rr in variants:
                with self.assertRaises(c.EvidenceError):h.verify_transport_receipts(d.p,result,rr)
            self.assertTrue(all(x.closed for x in (first,second,third)))
            self.assertTrue(all(x.connects==1 for x in (first,second,third)))

    def test_replay_empty_and_bodyless_receipts(self):
        # Real core replay, entirely synthetic parser receipts. Empty 200 is
        # a complete but wrong demo response, while 204/304 are bodyless.
        p=plan(config());scheduler=c.FixedScheduler(p);receipts=[]
        for i,(status,framing) in enumerate(((204,"none"),(304,"none"),(200,"content-length"))):
            start=p.scheduled(i);finish=start+1000;rid=p.request_id(i)
            scheduler.start(i,start)
            scheduler.result(i,finish,kind="response",http_status=status,
                             assertions={"body_exact":False},body_sha256=h.sha(b""))
            receipts.extend([dict(slot=i,request_id=rid,event="dispatch",at_ns=start,deadline_ns=p.deadline(i)),
                dict(slot=i,request_id=rid,event="complete",at_ns=finish,response_rid=None,
                     http_status=status,framing=framing,body_bytes=0,body_sha256=h.sha(b""),
                     kind="response",closed=True,peer_verified=True,reason=None)])
        end=T+3*c.NS;offset=1_800_000_000*c.NS
        journal=scheduler.seal(end,dict(mono_before_ns=end,utc_ns=end+offset,mono_after_ns=end),
                               all_owned_requests_settled=True,boot_sha256="b"*64)
        report=c.analyze(p,journal)
        self.assertEqual(report["counts"],dict(success=0,failure=3,unknown=0))
        self.assertEqual(h.verify_transport_receipts(p,report,receipts),
                         dict(dispatched=3,completed=3,cancelled=0))
        for idx,key,value in ((1,"framing","content-length"),(3,"framing","eof"),
                              (5,"framing","none"),(5,"body_bytes",1)):
            rr=copy.deepcopy(receipts);rr[idx][key]=value
            with self.subTest(idx=idx,key=key,value=value),self.assertRaises(c.EvidenceError):
                h.verify_transport_receipts(p,report,rr)

    def test_business_missing_rid_is_adapter_failure(self):
        cfg=config("business_read");clk=Clock();s=Sock(cl(b"{}",None))
        with tempfile.TemporaryDirectory() as root:
            d=self.create(root,cfg,[s],clk);d.launch(d.expire(clk())[0]);d.service(d.active[0],selectors.EVENT_WRITE);clk.n+=1000;d.service(d.active[0],selectors.EVENT_READ)
            r=[x for x in d.s.events if x["event"]=="result"][0];self.assertEqual(r["kind"],"adapter_error")
            d.events.close();d.transport.close()
if __name__=="__main__":unittest.main()
