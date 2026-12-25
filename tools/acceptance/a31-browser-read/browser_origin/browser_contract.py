#!/usr/bin/env python3
"""Pure guards and runtime proof helpers for the A3.1 candidate."""
import argparse
import base64
import hashlib
import importlib.metadata
import ipaddress
import json
import os
from pathlib import Path
import re
import signal
import stat
import sys
import time
from urllib.parse import urljoin, urlsplit, parse_qsl

COMMIT = "2c695443a9acc9a338aa02ebf42b1cd8b8c5b55c"
TREE = "be4a67804c30012baf2462c3efdeb7f232973cc1"
IMAGE = "sha256:51d31fdfacb0cff99a1a724152e34ae408d2bd4e7da310ff157450f49261cc59"
IMAGE_CONFIG = "sha256:17c62ea0e231dc5999c470e5e0352549803953d2044b4b17c4cd2f56b4c1df88"
PW_VERSION = "1.62.0"
CHROME_VERSION = "151.0.7922.34"
BROWSERS_JSON_SHA = "f306eed529599b1eaf2f8a85db9de2b23e1a3fe36c2b66434b7c9434fb627a99"
MAX_EVENTS = 512
PROOF_KEYS = {
    "schema", "marker", "mode", "source_commit", "source_tree", "image_manifest",
    "image_config", "worker_uid", "project_owns_all", "project_network_internal",
    "network_ipv4_isolated", "only_project_network", "no_published_ports",
    "no_daemon_socket", "readonly_root", "private_shm", "cap_drop_all",
    "no_new_privileges", "no_external_route", "origin", "expected_ipv4",
    "expected_port", "expected_subnet", "worker_ipv4", "worker_iface", "gateway_binary_sha256", "seed_rows", "seed_id",
    "project_id", "author_id", "status_id",
}
SECRET_KEYS = {"username", "password", "subject", "description"}
TRUE_KEYS = {
    "project_owns_all", "project_network_internal", "network_ipv4_isolated",
    "only_project_network", "no_published_ports", "no_daemon_socket",
    "readonly_root", "private_shm", "cap_drop_all", "no_new_privileges",
    "no_external_route",
}


class GateError(Exception):
    pass


def require(ok, gate):
    if not ok:
        raise GateError(gate)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def same_origin(origin, url):
    try:
        u = urlsplit(url)
        return (u.scheme == "http" and not u.username and not u.password
                and u.netloc == urlsplit(origin).netloc)
    except ValueError:
        return False


def path_only(url):
    try:
        p = urlsplit(url).path or "/"
        # Unknown characters are not written to receipts.
        return p if len(p) <= 240 and re.fullmatch(r"/[A-Za-z0-9_.%/~-]*", p) else "<omitted>"
    except ValueError:
        return "<omitted>"


def static_path(path):
    return path == "/favicon.ico" or path.startswith(("/assets/","/themes/","/plugin_assets/","/images/","/javascripts/","/stylesheets/"))

def known_read_path(origin, url, seed_id):
    if not same_origin(origin, url):
        return False
    u=urlsplit(url);path=u.path or "/"
    if not re.fullmatch(r"/[A-Za-z0-9_.~/\-]*",path) or any(s in (".","..") for s in path.split("/")):
        return False
    if path in {"/","/login","/my/page","/my/account","/issues/"+str(seed_id),
                "/issues/"+str(seed_id)+".json","/favicon.ico"}:
        return not u.query
    if static_path(path):
        return not u.query or re.fullmatch(r"(?:v=)?[A-Za-z0-9._-]{1,128}",u.query) is not None
    return False


def request_allowed(origin, method, url, seed_id):
    if method in ("GET", "HEAD"):
        return known_read_path(origin,url,seed_id)
    return (method=="POST" and same_origin(origin,url) and
            urlsplit(url).path=="/login" and not urlsplit(url).query)


def login_form_ok(req, origin, secret, seed_id):
    h=req.get("headers")
    if not isinstance(h,dict):
        return False
    content_type=[v for k,v in h.items() if k.lower()=="content-type"]
    if len(content_type)!=1 or not isinstance(content_type[0],str) or content_type[0].split(";")[0].strip().lower()!="application/x-www-form-urlencoded":
        return False
    raw=req.get("postData")
    if not isinstance(raw,str) or not 0<len(raw.encode())<=8192:
        return False
    try:
        pairs=parse_qsl(raw,keep_blank_values=True,strict_parsing=True,max_num_fields=10)
    except ValueError:
        return False
    d=dict(pairs)
    if len(d)!=len(pairs) or not {"username","password","authenticity_token"} <= set(d) or not set(d) <= {
            "username","password","authenticity_token","back_url","utf8","login"}:
        return False
    if d["username"]!=secret["username"] or d["password"]!=secret["password"] or not 0<len(d["authenticity_token"])<=1024:
        return False
    return not d.get("back_url")


class RequestGuard:
    """Per-browser request-stage gate including redirected hops, exactly one valid POST."""
    def __init__(self, origin, seed_id, secret):
        self.origin=origin
        self.seed_id=seed_id
        self.secret={"username":secret["username"],"password":secret["password"]}
        self.login_posts=0
        self.login_get_seen=False
    def permit(self, req):
        method=req.get("method");url=req.get("url")
        if type(method) is not str or type(url) is not str or not request_allowed(self.origin,method,url,self.seed_id):
            return False
        if not self.login_get_seen:
            fields=req.get("headers")
            if method!="GET" or url!=self.origin+"/login" or not isinstance(fields,dict) or any(
                    key.lower() in ("referer","referrer") for key in fields):
                return False
            self.login_get_seen=True
        if method=="POST":
            if self.login_posts!=0 or not login_form_ok(req,self.origin,self.secret,self.seed_id):
                return False
            self.login_posts+=1
        return True


def strict_json(raw):
    def fields(pairs):
        out={}
        for k,v in pairs:
            require(k not in out,"duplicate_json_key")
            out[k]=v
        return out
    return json.loads(raw,object_pairs_hook=fields)


def private_v4(value):
    if not isinstance(value, str):
        return False
    try:
        a = ipaddress.IPv4Address(value)
    except ValueError:
        return False
    return any(a in ipaddress.IPv4Network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def validate_contract(p, s):
    require(type(p) is dict and set(p) == PROOF_KEYS, "proof_schema")
    require(type(s) is dict and set(s) == SECRET_KEYS, "secret_schema")
    require(p["schema"] == "a31-browser-worker-v1", "schema_version")
    marker = p["marker"]
    require(isinstance(marker, str) and re.fullmatch(r"a31-[0-9a-f]{16}", marker), "marker")
    require(p["origin"] == "http://" + marker + ".test:3000", "logical_origin")
    require(p["mode"] in ("direct", "proxy"), "mode")
    require(p["source_commit"] == COMMIT and p["source_tree"] == TREE, "source_identity")
    require(p["image_manifest"] == IMAGE and p["image_config"] == IMAGE_CONFIG, "browser_image")
    require(type(p["worker_uid"]) is int and 1000 <= p["worker_uid"] <= 65535, "uid")
    require(all(p[k] is True for k in TRUE_KEYS), "isolation_receipt")
    require(private_v4(p["expected_ipv4"]) and private_v4(p["worker_ipv4"]) and type(p["expected_port"]) is int
            and p["expected_port"] == (3000 if p["mode"] == "direct" else 8080), "peer")
    try:
        subnet=ipaddress.IPv4Network(p["expected_subnet"],strict=True)
    except (ValueError,TypeError):
        raise GateError("owned_subnet")
    require(16<=subnet.prefixlen<=30 and any(subnet.subnet_of(ipaddress.IPv4Network(n)) for n in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16")), "owned_subnet")
    require(all(ipaddress.IPv4Address(p[k]) in subnet and ipaddress.IPv4Address(p[k]) not in (subnet.network_address,subnet.broadcast_address) for k in ("expected_ipv4","worker_ipv4")) and p["worker_ipv4"]!=p["expected_ipv4"],"owned_peers")
    require(isinstance(p["worker_iface"],str) and re.fullmatch(r"[A-Za-z0-9_]{1,15}",p["worker_iface"]) and p["worker_iface"]!="lo","owned_interface")
    require(isinstance(p["gateway_binary_sha256"], str) and re.fullmatch(r"[0-9a-f]{64}", p["gateway_binary_sha256"]), "gateway_sha")
    require(type(p["seed_rows"]) is int and p["seed_rows"] == 1, "seed_cardinality")
    require(all(type(p[k]) is int and 0 < p[k] < 2**31
                for k in ("seed_id", "project_id", "author_id", "status_id")), "seed_ids")
    require(s["username"] == marker + "-writer", "synthetic_user")
    require(isinstance(s["password"], str) and 16 <= len(s["password"]) <= 200
            and s["password"].isascii(), "synthetic_secret")
    require(s["subject"] == marker + "-seed 中文工单", "synthetic_subject")
    require(s["description"] == "A3.1 known persisted fixture 中文", "synthetic_description")


def api_check(obj, p, s):
    issue = obj.get("issue", {}) if type(obj) is dict else {}
    def actual_id(k):
        v = issue.get(k, {}) if type(issue) is dict else {}
        return v.get("id") if type(v) is dict else None
    vals=[issue.get("id") if type(issue) is dict else None]+[actual_id(k) for k in ("project","author","status")]
    return (all(type(v) is int for v in vals) and vals==[p["seed_id"],p["project_id"],p["author_id"],p["status_id"]]
            and issue.get("subject") == s["subject"]
            and issue.get("description") == s["description"])


def runtime_preflight(p):
    require(os.geteuid() == p["worker_uid"] and os.getuid() == p["worker_uid"], "actual_worker_uid")
    require(os.environ.get("HOME") == "/tmp/a31-home" and Path("/tmp/a31-home").is_dir()
            and Path("/tmp/a31-home").stat().st_uid == os.geteuid(), "private_home")
    require(not Path("/var/run/docker.sock").exists(), "daemon_socket")
    from network_guard import actual_isolated_routes
    actual_isolated_routes(p)
    require(bool(os.statvfs("/").f_flag & os.ST_RDONLY), "actual_readonly_root")
    status = dict(line.split(":",1) for line in Path("/proc/self/status").read_text().splitlines() if ":" in line)
    require(int(status.get("CapEff","-1").strip(),16) == 0 and
            status.get("NoNewPrivs","").strip() == "1", "actual_caps_no_new_privs")
    require(sys.version_info[:2] == (3, 12), "python_abi")
    require(all(importlib.metadata.version(k) == v for k, v in {
        "playwright":"1.62.0", "greenlet":"3.5.5", "pyee":"13.0.1", "typing_extensions":"4.16.0"
    }.items()), "driver_packages")


def primary_receipt(response, p, optional_rid=False):
    require(response is not None, "missing_http_response")
    require(same_origin(p["origin"], response.url), "response_origin")
    addr = response.server_addr()
    require(type(addr) is dict and addr.get("ipAddress") == p["expected_ipv4"]
            and addr.get("port") == p["expected_port"], "cdp_actual_peer")
    rid = response.header_value("x-request-id")
    require((rid is None and optional_rid) or (isinstance(rid, str) and
            re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", rid)), "request_id")
    loc = response.header_value("location")
    if loc:
        require(same_origin(p["origin"], urljoin(response.url, loc)), "redirect_origin")
    require(response.finished() is None, "response_not_finished")
    return {"method": response.request.method, "path":path_only(response.url),
            "status":response.status, "rid":rid, "peer_verified":True,
            "peer_ipv4":addr["ipAddress"], "peer_port":addr["port"],
            "location_same_origin": None if not loc else True}



