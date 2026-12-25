#!/usr/bin/env python3
# Narrow in-network HTTP transport. No Docker/SQL capability, no shell or disk writes.
import base64
import errno
import http.client
import ipaddress
import json
from pathlib import Path
import re
import socket
import signal
import time
import sys
import urllib.parse

MAX_BODY = 8 * 1024 * 1024
MAX_INPUT = 2 * 1024 * 1024
AUTHORITY = re.compile(r'a31-[a-f0-9]{16}\.test:3000\Z')
ALLOWED_HEADERS = {'Host','Accept','User-Agent','Accept-Encoding','Connection','Cookie','Content-Type','Content-Length','Origin','Referer','Authorization'}


class TransportGate(ValueError):
    pass


def require(condition):
    if not condition:
        raise TransportGate('transport policy rejected')


def isolated_routes(ipv4, ipv6, inet6, subnet):
    # Linux proc route tables inside this restricted worker only.
    net=ipaddress.IPv4Network(subnet,strict=True);rows=ipv4.splitlines()
    require(bool(rows) and rows[0].split()[:8]==['Iface','Destination','Gateway','Flags','RefCnt','Use','Metric','Mask'])
    connected=False
    def ipv4hex(value):
        require(re.fullmatch(r'[0-9A-Fa-f]{8}',value) is not None)
        return int.from_bytes(bytes.fromhex(value),'little')
    for row in rows[1:]:
        cols=row.split();require(len(cols)>=8 and re.fullmatch(r'[0-9A-Fa-f]{4,8}',cols[3]) is not None)
        dest=ipv4hex(cols[1]);gateway=ipv4hex(cols[2]);mask=ipv4hex(cols[7]);flags=int(cols[3],16)
        network=ipaddress.IPv4Network((str(ipaddress.IPv4Address(dest)),str(ipaddress.IPv4Address(mask))),strict=True)
        if flags&1 and not flags&0x200:
            require(gateway==0 and (network.subnet_of(net) or (cols[0]=='lo' and network.subnet_of(ipaddress.IPv4Network('127.0.0.0/8')))))
            if cols[0]!='lo' and network==net:connected=True
    require(connected)
    for row in ipv6.splitlines():
        cols=row.split();require(len(cols)==10 and all(re.fullmatch(r'[0-9a-fA-F]+',x) for x in cols[:9]) and len(cols[0])==32 and len(cols[2])==32 and len(cols[4])==32)
        # Kernel may retain a reject/unreachable default on lo. No eligible
        # non-loopback IPv6 route, not even link local.
        if int(cols[8],16)&1 and not int(cols[8],16)&0x200:require(cols[-1]=='lo')
    for row in inet6.splitlines():
        cols=row.split();require(len(cols)==6 and re.fullmatch(r'[0-9a-fA-F]{32}',cols[0]) is not None)
        require(cols[-1]=='lo' and ipaddress.IPv6Address(int(cols[0],16)).is_loopback)
    return True


def connections(request):
    require(isinstance(request,dict) and set(request)=={'mode','authority','endpoints','subnet','method','target','headers','body_b64','timeout_s','not_after_unix_ns'})
    authority=request['authority']; require(isinstance(authority,str) and AUTHORITY.fullmatch(authority) is not None)
    endpoints=request['endpoints'];require(isinstance(endpoints,dict) and set(endpoints)=={'direct','proxy'})
    net=ipaddress.IPv4Network(request['subnet'],strict=True);require(net.prefixlen>=16)
    seen=set()
    for mode,expected_port in [('direct',3000),('proxy',8080)]:
        endpoint=endpoints[mode];require(isinstance(endpoint,dict) and set(endpoint)=={'ip','port'})
        ip=ipaddress.IPv4Address(endpoint['ip']);require(ip in net and ip not in seen and ip not in (net.network_address,net.broadcast_address) and type(endpoint['port']) is int and endpoint['port']==expected_port)
        seen.add(ip)
    mode=request['mode']; require(mode in endpoints)
    method=request['method'];target=request['target'];headers=request['headers']
    require(method in ('GET','HEAD','POST') and isinstance(target,str) and 0<len(target)<=8192 and target.startswith('/') and not target.startswith('//') and not any(ord(c)<32 for c in target))
    split=urllib.parse.urlsplit(target); require(not split.scheme and not split.netloc and not split.fragment)
    require(isinstance(headers,dict) and set(headers)<=ALLOWED_HEADERS and all(isinstance(v,str) and not any(c in v for c in '\r\n') for v in headers.values()))
    allowed_host=authority
    if mode=='direct' and method=='GET' and target=='/healthz':
        require(headers.get('Host') in (authority,authority.split(':')[0]))
    else:require(headers.get('Host')==authority)
    require(headers.get('Connection')=='close' and headers.get('Accept-Encoding')=='identity')
    if 'Authorization' in headers:
        require(method=='GET' and re.fullmatch(r'/issues/[1-9][0-9]*\.json',target) is not None and headers['Authorization'].startswith('Basic ') and 'Cookie' not in headers)
    body64=request['body_b64'];body=None
    if method=='POST':
        require(target=='/login' and isinstance(body64,str) and headers.get('Origin')=='http://'+authority and headers.get('Referer','').startswith('http://'+authority+'/') and headers.get('Content-Type','').startswith(('multipart/form-data;','application/x-www-form-urlencoded')))
        body=base64.b64decode(body64,validate=True);require(len(body)<=1048576 and headers.get('Content-Length')==str(len(body)))
    else:require(body64 is None and 'Content-Length' not in headers)
    timeout=request['timeout_s'];require(type(timeout) in (int,float) and 0<timeout<=15 and type(request['not_after_unix_ns']) is int and request['not_after_unix_ns']>0)
    return endpoints[mode],method,target,headers,body,timeout


def routes_ok(subnet):
    return isolated_routes(Path('/proc/net/route').read_text(),Path('/proc/net/ipv6_route').read_text(),Path('/proc/net/if_inet6').read_text(),subnet)


def error(kind,exc):
    # No raw exception messages: they may contain response/status/secret material.
    return {'kind':kind,'exception_type':type(exc).__name__}


def exchange(request, check_routes=routes_ok):
    try:
        endpoint,method,target,headers,body,timeout=connections(request)
        require(check_routes(request["subnet"]))
    except (ValueError,TypeError,KeyError,OSError) as exc:
        return error('policy_error',exc)
    conn=http.client.HTTPConnection(endpoint['ip'],endpoint['port'],timeout=timeout)
    try:
        try:
            conn.connect()
        except (OSError,TimeoutError) as exc:
            return error('connect_error',exc)
        peer=conn.sock.getpeername()
        if tuple(peer)!=(endpoint['ip'],endpoint['port']):
            return error('policy_error',TransportGate())
        try:
            conn.request(method,target,body=body,headers=headers,encode_chunked=False)
            response=conn.getresponse();raw=response.read(MAX_BODY+1)
            require(len(raw)<=MAX_BODY)
            ordered=[[k,v] for k,v in response.headers.raw_items()]
            return {'kind':'ok','version':response.version,'status':response.status,'headers':ordered,'body_b64':base64.b64encode(raw).decode('ascii'),'peer':[peer[0],peer[1]],'no_default_routes':True,'isolated_routes_verified':True}
        except (OSError,http.client.HTTPException,ValueError) as exc:
            return error('read_or_protocol_error',exc)
    finally:
        conn.close()


STOP_CONNECT_NS = 5_000_000_000
STOP_MARGIN_NS = 500_000_000


def stopped_health(request, worker_started_ns, deadline_ns, check_routes=routes_ok):
    # Dedicated one-shot controlled stopped-app GET with its own connect
    # sub-deadline. Never accept policy/read/global deadline as connect failure.
    phase='policy'; phase_started=time.monotonic_ns(); connect_remaining=0
    routes_verified=False;peer_verified=False;request_sent=False;conn=None
    def move(value):
        nonlocal phase,phase_started
        phase=value;phase_started=time.monotonic_ns()
    def receipt(kind,code,exc_type,status=None):
        now=time.monotonic_ns()
        return {'kind':kind,'phase':phase,'error_code':code,'exception_type':exc_type,
                'worker_elapsed_ns':now-worker_started_ns,'phase_elapsed_ns':now-phase_started,
                'worker_budget_ns':deadline_ns-worker_started_ns,'connect_timeout_ns':STOP_CONNECT_NS,
                'remaining_at_connect_ns':connect_remaining,'isolated_routes_verified':routes_verified,
                'peer_verified':peer_verified,'request_sent':request_sent,'http_status':status}
    try:
        require(isinstance(request,dict) and request.get('kind')=='stopped_health' and request.get('connect_timeout_s')==5)
        base={k:v for k,v in request.items() if k not in ('kind','connect_timeout_s')}
        endpoint,method,target,headers,body,timeout=connections(base)
        require(base['mode']=='direct' and method=='GET' and target=='/healthz' and body is None and timeout==15 and headers=={'Host':base['authority'].split(':')[0],'Connection':'close','Accept-Encoding':'identity'})
        require(check_routes(base['subnet']));routes_verified=True
        conn=http.client.HTTPConnection(endpoint['ip'],endpoint['port'],timeout=5)
        move('connect');connect_remaining=deadline_ns-time.monotonic_ns()
        if connect_remaining<=STOP_CONNECT_NS+STOP_MARGIN_NS:
            return receipt('deadline_error','INSUFFICIENT_CONNECT_MARGIN','WorkerDeadline')
        try:
            conn.connect()
        except OSError as exc:
            # Source is exactly connect(), not DNS guess, request or response.
            classes={errno.ECONNREFUSED:'CONNECTION_REFUSED',errno.EHOSTUNREACH:'HOST_UNREACHABLE',errno.ENETUNREACH:'NETWORK_UNREACHABLE',errno.ETIMEDOUT:'CONNECT_TIMEOUT'}
            code='CONNECT_TIMEOUT' if isinstance(exc,TimeoutError) else classes.get(exc.errno)
            typ='TimeoutError' if isinstance(exc,TimeoutError) else ('ConnectionRefusedError' if isinstance(exc,ConnectionRefusedError) else 'OSError')
            if code is None:return receipt('policy_error','OTHER_CONNECT_OS_ERROR',typ)
            return receipt('connect_error',code,typ)
        move('peer')
        require(tuple(conn.sock.getpeername())==(endpoint['ip'],endpoint['port']));peer_verified=True
        remaining=deadline_ns-time.monotonic_ns()
        if remaining<=0:raise WorkerDeadline('absolute worker deadline')
        conn.sock.settimeout(remaining/1e9)
        move('write')
        request_sent=True
        conn.request(method,target,body=None,headers=headers,encode_chunked=False)
        move('read')
        response=conn.getresponse();raw=response.read(MAX_BODY+1)
        require(len(raw)<=MAX_BODY)
        # Any accepted old-peer connection/response fails the stopped gate.
        return receipt('http_response','CONNECTED_HTTP_RESPONSE','None',response.status)
    except WorkerDeadline:
        return receipt('deadline_error','ABSOLUTE_WORKER_DEADLINE','WorkerDeadline')
    except (OSError,http.client.HTTPException,ValueError,TypeError,KeyError):
        return receipt('read_or_protocol_error' if phase in ('write','read') else 'policy_error','READ_OR_PROTOCOL_ERROR' if phase in ('write','read') else 'POLICY_OR_PEER_ERROR','OtherError')
    finally:
        if conn is not None:conn.close()


def topology(request, check_routes=routes_ok):
    # Only the two fixed logical service DNS names inside the isolated network.
    try:
        require(isinstance(request,dict) and set(request)=={'kind','authority','endpoints','subnet','not_after_unix_ns'} and request['kind']=='topology')
        policy={'mode':'direct','authority':request['authority'],'endpoints':request['endpoints'],'subnet':request['subnet'],'method':'GET','target':'/healthz','headers':{'Host':request['authority'],'Connection':'close','Accept-Encoding':'identity'},'body_b64':None,'timeout_s':1,'not_after_unix_ns':request['not_after_unix_ns']}
        connections(policy);require(check_routes(request["subnet"]))
        actual={}
        for mode,host in [('direct',request['authority'].split(':')[0]),('proxy','gateway')]:
            ep=request['endpoints'][mode]
            found={x[4][0] for x in socket.getaddrinfo(host,ep['port'],socket.AF_INET,socket.SOCK_STREAM)}
            require(found=={ep['ip']});actual[mode]=sorted(found)
        return {'kind':'topology_ok','dns_peers':actual,'no_default_routes':True,'isolated_routes_verified':True}
    except (ValueError,TypeError,KeyError,OSError) as exc:
        return error('policy_error',exc)


class WorkerDeadline(RuntimeError):
    pass


def alarm_handler(signum,frame):
    raise WorkerDeadline('absolute worker deadline')


def main():
    started=time.monotonic();started_ns=time.monotonic_ns()
    signal.signal(signal.SIGALRM,alarm_handler)
    signal.setitimer(signal.ITIMER_REAL,15.0)
    try:
        raw=sys.stdin.buffer.read(MAX_INPUT+1);require(len(raw)<=MAX_INPUT)
        data=json.loads(raw);require(isinstance(data,dict))
        timeout=15.0 if data.get('kind')=='topology' else data.get('timeout_s')
        require(type(timeout) in (int,float) and 0<timeout<=15 and type(data.get('not_after_unix_ns')) is int)
        remaining=min(timeout-(time.monotonic()-started),(data['not_after_unix_ns']-time.time_ns())/1e9)
        if remaining<=0:raise WorkerDeadline('expired outer request')
        signal.setitimer(signal.ITIMER_REAL,remaining)
        if data.get('kind')=='topology':result=topology(data)
        elif data.get('kind')=='stopped_health':result=stopped_health(data,started_ns,min(started_ns+15_000_000_000,time.monotonic_ns()+int(remaining*1e9)))
        else:result=exchange(data)
    except WorkerDeadline as exc:
        result=error('deadline_error',exc)
    except Exception as exc:
        result=error('policy_error',exc)
    finally:
        signal.setitimer(signal.ITIMER_REAL,0)
    # Bounded output only; a partial output/pipe failure is nonzero, never a
    # successful or connect-error receipt. No late replay.
    try:
        signal.setitimer(signal.ITIMER_REAL,1.0)
        sys.stdout.write(json.dumps(result,separators=(',',':'))+'\n');sys.stdout.flush()
    except (WorkerDeadline,OSError):
        return 1
    finally:
        signal.setitimer(signal.ITIMER_REAL,0)
    return 0


if __name__=='__main__':
    sys.exit(main())
