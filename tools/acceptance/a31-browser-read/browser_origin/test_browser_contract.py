#!/usr/bin/env python3
"""Pure guards only. No browser, sockets, Docker or external network."""
import unittest
from copy import deepcopy
from urllib.parse import urlencode
from browser_contract import (COMMIT,TREE,IMAGE,IMAGE_CONFIG,TRUE_KEYS,GateError,
    validate_contract,request_allowed,RequestGuard,private_v4,path_only,same_origin,
    api_check,primary_receipt,strict_json,static_path)
from network_guard import route_guard,NetworkAudit
M="a31-0123456789abcdef"
O="http://"+M+".test:3000"
def fixture():
    p={"schema":"a31-browser-worker-v1","marker":M,"mode":"direct","source_commit":COMMIT,
       "source_tree":TREE,"image_manifest":IMAGE,"image_config":IMAGE_CONFIG,"worker_uid":1000,
       "origin":O,"expected_ipv4":"172.20.0.2","expected_port":3000,"expected_subnet":"172.20.0.0/24",
       "worker_ipv4":"172.20.0.3","worker_iface":"eth0","gateway_binary_sha256":"a"*64,
       "seed_rows":1,"seed_id":7,"project_id":2,"author_id":3,"status_id":1}
    p.update({k:True for k in TRUE_KEYS})
    s={"username":M+"-writer","password":"DUMMY-pure-test-password","subject":M+"-seed 中文工单",
       "description":"A3.1 known persisted fixture 中文"}
    return p,s
def login_req(s,**extra):
    x={"username":s["username"],"password":s["password"],"authenticity_token":"synthetic-csrf","login":"Login"}
    x.update(extra)
    return {"method":"POST","url":O+"/login","headers":{"Content-Type":"application/x-www-form-urlencoded"},
            "postData":urlencode(x)}
class Req:
    method="GET"
class Fake:
    request=Req();status=200;url=O+"/issues/7"
    def __init__(self,peer="172.20.0.2",port=3000,rid="synthetic-1",loc=None,finished=None):
        self.addr={"ipAddress":peer,"port":port};self.rid=rid;self.loc=loc;self.end=finished
    def server_addr(self):return self.addr
    def header_value(self,key):return self.rid if key=="x-request-id" else self.loc
    def finished(self):return self.end
HEADER="Iface Destination Gateway Flags RefCnt Use Metric Mask MTU Window IRTT\n"
OWN="eth0 000014AC 00000000 0001 0 0 0 00FFFFFF 0 0 0\n"
def start(id,path,method="GET",redirect=None):
    d={"requestId":id,"request":{"method":method,"url":O+path}}
    if redirect is not None:d["redirectResponse"]=redirect
    return d
def resp(path,status=200,ip="172.20.0.2",port=3000):
    return {"url":O+path,"status":status,"remoteIPAddress":ip,"remotePort":port}
def received(id,path,status=200,ip="172.20.0.2"):
    return {"requestId":id,"response":resp(path,status,ip)}
class Guards(unittest.TestCase):
    def test_valid_direct_proxy(self):
        p,s=fixture();validate_contract(p,s);p["mode"]="proxy";p["expected_port"]=8080;validate_contract(p,s)
    def test_bad_proof(self):
        for k,v in [("mode","other"),("worker_uid",0),("expected_port",8080),("expected_ipv4","8.8.8.8"),
                    ("worker_ipv4","172.21.0.3"),("worker_iface","lo"),("expected_subnet","0.0.0.0/0"),
                    ("seed_rows",3),("source_commit","bad"),("image_manifest","bad"),
                    ("project_network_internal",False),("origin","https://example.com"),("unknown",True)]:
            p,s=fixture();p[k]=v
            with self.subTest(k=k),self.assertRaises(GateError):validate_contract(p,s)
    def test_synthetic_user(self):
        p,s=fixture();s["username"]="another-user"
        with self.assertRaises(GateError):validate_contract(p,s)
    def test_same_origin(self):
        self.assertTrue(same_origin(O,O+"/"))
        for x in ["https://"+M+".test:3000/","http://"+M+".test:8080/",
                  "http://user@"+M+".test:3000/","https://example.com/", "file:///tmp/a"]:
            with self.subTest(x=x):self.assertFalse(same_origin(O,x))
    def test_only_known_reads_login(self):
        for path in ("/login","/my/page","/my/account","/issues/7","/issues/7.json","/assets/application-12.css"):
            self.assertTrue(request_allowed(O,"GET",O+path,7))
        for m,p in [("POST","/logout"),("POST","/issues"),("POST","/%6cogin"),
                    ("PUT","/issues/7"),("PATCH","/issues/7"),("DELETE","/issues/7"),
                    ("GET","/issues/8"),("GET","/admin"),("GET","/assets/../admin"),
                    ("GET","/issues/7?token=not-allowed"),("GET","/assets/foo%2fbar")]:
            with self.subTest(m=m,p=p):self.assertFalse(request_allowed(O,m,O+p,7))
        self.assertFalse(request_allowed(O,"GET","https://example.com",7))
    def test_guard_redirect_replay_and_valid_form(self):
        p,s=fixture();g=RequestGuard(O,7,s)
        self.assertTrue(g.permit({"method":"GET","url":O+"/login","headers":{}}))
        self.assertTrue(g.permit(login_req(s)))
        self.assertFalse(g.permit(login_req(s)))
        self.assertFalse(g.permit({"method":"POST","url":O+"/issues/7"}))
        self.assertTrue(g.permit({"method":"GET","url":O+"/my/page"}))
        self.assertFalse(g.permit({"method":"GET","url":"http://172.20.0.4:3000/"}))
        self.assertEqual(g.login_posts,1)
    def test_first_login_get_no_referer(self):
        p,s=fixture()
        for bad in ({"method":"GET","url":O+"/login","headers":{"Referer":O+"/"}}, {"method":"GET","url":O+"/my/page","headers":{}}, login_req(s)):
            self.assertFalse(RequestGuard(O,7,s).permit(bad))
    def test_reject_login_override_and_duplicates(self):
        p,s=fixture()
        for req in [login_req(s,_method="patch"),login_req(s,back_url="http://else.test/"),login_req(s,back_url="/my/account"),
                    login_req(s,authenticity_token=""),login_req(s,username="other")]:
            g=RequestGuard(O,7,s);self.assertTrue(g.permit({"method":"GET","url":O+"/login","headers":{}}))
            self.assertFalse(g.permit(req))
        req=login_req(s);req["postData"]+="&password=x"
        g=RequestGuard(O,7,s);self.assertTrue(g.permit({"method":"GET","url":O+"/login","headers":{}}))
        self.assertFalse(g.permit(req))
    def test_static_classification(self):
        for path in ("/favicon.ico","/assets/app.css","/themes/default/app.css","/plugin_assets/p.js","/images/a.png","/javascripts/a.js","/stylesheets/a.css"):
            self.assertTrue(static_path(path));self.assertTrue(request_allowed(O,"GET",O+path,7))
        self.assertFalse(static_path("/issues/7"))
    def test_strict_json(self):
        self.assertEqual(strict_json(b'{"x":1}'),{"x":1})
        with self.assertRaises(GateError):strict_json(b'{"x":1,"x":2}')
    def test_redacts_query(self):
        self.assertEqual(path_only(O+"/issues/7?token=example"),"/issues/7")
    def test_private_peer(self):
        for ip in ("10.1.1.1","172.16.1.2","192.168.1.2"):self.assertTrue(private_v4(ip))
        for ip in ("127.0.0.1","169.254.1.2","8.8.8.8","::1",None):self.assertFalse(private_v4(ip))
    def test_route_valid(self):
        z="0"*32
        route_guard(HEADER+OWN,f"{z} 00 {z} 00 {z} 00000000 00000000 00000000 00200200 lo\n",
                    "00000000000000000000000000000001 01 80 10 80 lo\n","172.20.0.0/24","eth0")
        route_guard(HEADER+OWN,None,None,"172.20.0.0/24","eth0")
    def test_route_missing_default_foreign(self):
        for v4 in ("",HEADER,HEADER+OWN+"eth0 00000000 010014AC 0003 0 0 0 00000000 0 0 0\n",
                   HEADER+OWN+"eth1 000015AC 00000000 0001 0 0 0 00FFFFFF 0 0 0\n"):
            with self.assertRaises((GateError,ValueError)):route_guard(v4,None,None,"172.20.0.0/24","eth0")
    def test_route_ipv6(self):
        z="0"*32
        with self.assertRaises(GateError):route_guard(HEADER+OWN,f"{z} 00 {z} 00 {z} 0 0 0 00000001 eth0\n",None,"172.20.0.0/24","eth0")
        with self.assertRaises(GateError):route_guard(HEADER+OWN,None,
            "fe800000000000000000000000000001 02 40 20 80 eth0\n","172.20.0.0/24","eth0")
    def test_api_semantics(self):
        p,s=fixture(); x={"issue":{"id":7,"project":{"id":2},"author":{"id":3},"status":{"id":1},
                                   "subject":s["subject"],"description":s["description"]}}
        self.assertTrue(api_check(x,p,s))
        for k,v in [("id",8),("author",None),("project",{"id":9}),("status",{"id":5}),("status",{"id":True}),("id",True),("subject","wrong")]:
            y=deepcopy(x);y["issue"][k]=v;self.assertFalse(api_check(y,p,s))
    def test_peer_and_rid(self):
        p,s=fixture();self.assertTrue(primary_receipt(Fake(),p)["peer_verified"])
        for x in [Fake(peer="172.20.0.3"),Fake(port=8080),Fake(rid=None),Fake(rid="contains space"),
                  Fake(loc="https://example.com/"),Fake(finished="not finished")]:
            with self.assertRaises(GateError):primary_receipt(x,p)
        self.assertTrue(primary_receipt(Fake(loc="/my/account"),p)["location_same_origin"])
    def test_terminal_redirect_chain(self):
        p,s=fixture();n=NetworkAudit(p)
        n.start(start("r","/login","POST"))
        n.start(start("r","/my/page","GET",resp("/login",302)))
        n.response(received("r","/my/page"));n.finish({"requestId":"r"})
        expected=[{"method":"POST","path":"/login","status":302},{"method":"GET","path":"/my/page","status":200}]
        n.verify(expected);self.assertEqual(n.snapshot()["redirects"],1)
    def test_pending_and_failed(self):
        p,s=fixture();n=NetworkAudit(p);n.start(start("r","/issues/7"))
        with self.assertRaises(GateError):n.verify([])
        n.fail({"requestId":"r"})
        with self.assertRaises(GateError):n.verify([])
    def test_orphan_wrong_peer_and_mismatch(self):
        p,s=fixture();n=NetworkAudit(p)
        with self.assertRaises(GateError):n.finish({"requestId":"x"})
        n.start(start("r","/issues/7"))
        with self.assertRaises(GateError):n.response(received("r","/issues/7",ip="172.20.0.9"))
        n.response(received("r","/issues/7"));n.finish({"requestId":"r"})
        with self.assertRaises(GateError):n.verify([])
        with self.assertRaises(GateError):n.start(start("r","/issues/7"))
if __name__=="__main__":unittest.main(verbosity=2)

