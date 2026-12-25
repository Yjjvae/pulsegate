#!/usr/bin/env python3
"""Strict own-route and CDP Network terminal audit; testable without real browser."""
from collections import Counter
import fcntl
import ipaddress
from pathlib import Path
import socket
import struct
from browser_contract import require,sha,same_origin,path_only,request_allowed

def little_ip(text):
    require(len(text)==8,"route_hex")
    return ipaddress.IPv4Address(struct.pack("<I",int(text,16)))

def route_guard(v4,v6,if6,subnet,iface):
    """Every eligible IPv4 route is the single connected owned subnet (optional lo)."""
    net=ipaddress.IPv4Network(subnet,strict=True)
    lines=v4.splitlines()
    require(bool(lines) and lines[0].split()==[
        "Iface","Destination","Gateway","Flags","RefCnt","Use","Metric","Mask","MTU","Window","IRTT"],"ipv4_route_header")
    own=0
    for line in lines[1:]:
        c=line.split()
        require(len(c)==11,"ipv4_route_parse")
        dest,gw,mask=little_ip(c[1]),little_ip(c[2]),little_ip(c[7])
        flags=int(c[3],16)
        require(flags & 1 and int(gw)==0,"unexpected_ipv4_route")
        if c[0]=="lo":
            require(str(dest)=="127.0.0.0" and str(mask)=="255.0.0.0","loopback_route")
        else:
            require(c[0]==iface and dest==net.network_address and mask==net.netmask,
                    "foreign_ipv4_route")
            own+=1
    require(own==1,"one_owned_connected_route")
    # Kernel IPv6 may be disabled (both files absent); if present permit only
    # loopback and rejected/unreachable routes. Any non-lo IPv6 address fails.
    if if6 is not None:
        for line in if6.splitlines():
            c=line.split()
            require(len(c)==6 and len(c[0])==32,"ipv6_address_parse")
            require(c[5]=="lo" and int(c[0],16)==1,"nonloopback_ipv6_address")
    if v6 is not None:
        for line in v6.splitlines():
            c=line.split()
            require(len(c)==10 and len(c[0])==32,"ipv6_route_parse")
            flags=int(c[8],16)
            require(c[9]=="lo" or not(flags&1) or bool(flags&0x200),"foreign_ipv6_route")

def actual_isolated_routes(p):
    iface=p["worker_iface"]
    require({n for _,n in socket.if_nameindex()}=={"lo",iface},"single_owned_interface")
    # Local kernel metadata only; the datagram socket is never connected/sent.
    with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as sock:
        req=struct.pack("256s",iface.encode("ascii"))
        addr=ipaddress.IPv4Address(fcntl.ioctl(sock.fileno(),0x8915,req)[20:24])
        mask=ipaddress.IPv4Address(fcntl.ioctl(sock.fileno(),0x891b,req)[20:24])
    net=ipaddress.IPv4Network(p["expected_subnet"],strict=True)
    require(str(addr)==p["worker_ipv4"] and mask==net.netmask,"own_worker_ipv4_and_mask")
    def optional(path):
        q=Path(path)
        return q.read_text() if q.exists() else None
    route_guard(Path("/proc/net/route").read_text(),optional("/proc/net/ipv6_route"),
                optional("/proc/net/if_inet6"),p["expected_subnet"],iface)

class NetworkAudit:
    """CDP requestWillBeSent -> response/redirect -> finished/failed, per hop."""
    def __init__(self,p,cap=512):
        self.p=p
        self.cap=cap
        self.rows=[]
        self.active={}
        self.seen=set()
    def _request_id(self,event):
        rid=event.get("requestId")
        require(type(rid) is str and 0<len(rid)<=128,"cdp_request_id")
        return rid
    def _response(self,row,response):
        url=response.get("url","")
        require(same_origin(self.p["origin"],url) and path_only(url)==row["path"],"cdp_response_url")
        require(response.get("remoteIPAddress")==self.p["expected_ipv4"] and
                response.get("remotePort")==self.p["expected_port"],"cdp_network_peer")
        require(not any(response.get(k,False) for k in ("fromDiskCache","fromServiceWorker","fromPrefetchCache")),
                "cdp_unexpected_cache")
        v=response.get("status")
        require(type(v) in (int,float) and 100<=v<=599 and int(v)==v,"cdp_status")
        require(row.get("status") in (None,int(v)),"cdp_response_conflict")
        row["status"]=int(v)
        row["peer_verified"]=True
        row["response_seen"]=True
    def start(self,e):
        rid=self._request_id(e);req=e.get("request") or {}
        method,url=req.get("method"),req.get("url")
        require(type(method) is str and type(url) is str and
                request_allowed(self.p["origin"],method,url,self.p["seed_id"]),"cdp_sent_request")
        prior=self.active.get(rid)
        if "redirectResponse" in e:
            require(prior is not None,"cdp_orphan_redirect")
            self._response(prior,e["redirectResponse"])
            require(300<=prior["status"]<400,"cdp_redirect_status")
            prior["terminal"]="redirect"
        else:
            require(prior is None and rid not in self.seen,"cdp_reused_request_id")
        self.seen.add(rid)
        require(len(self.rows)<self.cap,"cdp_event_cap")
        row={"sequence":len(self.rows)+1,"network_id_digest":sha((self.p["marker"]+":"+rid).encode()),
             "method":method,"path":path_only(url),"response_seen":False,"peer_verified":False,
             "status":None,"terminal":None}
        self.rows.append(row)
        self.active[rid]=row
    def response(self,e):
        rid=self._request_id(e);row=self.active.get(rid)
        require(row is not None,"cdp_orphan_response")
        self._response(row,e["response"])
    def finish(self,e):
        rid=self._request_id(e);row=self.active.pop(rid,None)
        require(row is not None and row["response_seen"],"cdp_orphan_finish")
        row["terminal"]="finished"
    def fail(self,e):
        rid=self._request_id(e);row=self.active.pop(rid,None)
        require(row is not None,"cdp_orphan_failure")
        row["terminal"]="failed"
    def snapshot(self):
        return {"hops":self.rows,"pending":len(self.active),
                "failed":sum(x["terminal"]=="failed" for x in self.rows),
                "redirects":sum(x["terminal"]=="redirect" for x in self.rows)}
    def verify(self,receipts):
        require(self.rows and not self.active and
                all(x["terminal"] in ("finished","redirect") and x["response_seen"] and
                    x["peer_verified"] for x in self.rows),"cdp_incomplete_or_failed")
        a=Counter((x["method"],x["path"],x["status"]) for x in self.rows)
        b=Counter((x["method"],x["path"],x["status"]) for x in receipts)
        require(a==b,"cdp_playwright_hop_reconciliation")

