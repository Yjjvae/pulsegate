"""A3.1 HTTP/1.1 browser-equivalent form client; no JS/browser claims.
Logical origin is unchanged while physical dial target is a verified isolated internal peer.
"""
import hashlib
import base64
import http.client
import ipaddress
import http.cookiejar
import re
import secrets
import time
import urllib.parse as url
import urllib.request
from email.message import Message
from html.parser import HTMLParser
from dataclasses import dataclass, field

MAX_BODY = 8 * 1024 * 1024
ID_RE = re.compile(r"[A-Za-z0-9._-]{1,128}\Z")


class GateError(ValueError):
    """Only locally defined, non-sensitive gate messages."""


def require(condition, gate):
    if not condition:
        raise GateError(gate)


@dataclass
class Form:
    attrs: dict
    pairs: list = field(default_factory=list)
    options: dict = field(default_factory=dict)

    def has(self, name):
        return any(key == name for key, _ in self.pairs) or name in self.options

    def one(self, name):
        values = [v for k, v in self.pairs if k == name]
        require(len(values) == 1, f"form requires exactly one {name}")
        return values[0]

    def encode(self, overrides):
        require(self.attrs.get("method", "get").lower() == "post", "unexpected form method")
        require(bool(self.one("authenticity_token")), "missing CSRF token")
        for key, val in overrides.items():
            require(self.has(key), f"form field missing: {key}")
            if key in self.options:
                require(str(val) in self.options[key], f"form option unavailable: {key}")
        pairs = [(k, v) for k, v in self.pairs if k not in overrides]
        pairs.extend((k, str(v)) for k, v in overrides.items())
        enctype = self.attrs.get("enctype", "application/x-www-form-urlencoded").lower()
        if enctype == "application/x-www-form-urlencoded":
            return enctype, url.urlencode(pairs).encode("ascii")
        require(enctype == "multipart/form-data", "unsupported browser form encoding")
        boundary = "----A31" + secrets.token_hex(16)
        body = bytearray()
        for key, value in pairs:
            require(not any(c in key for c in '\r\n"'), "invalid multipart field name")
            require(boundary not in value, "multipart boundary collision")
            body.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n'.encode())
            # HTML form line endings are CRLF; use single-line test descriptions.
            body.extend(value.replace('\r\n', '\n').replace('\r', '\n').replace('\n', '\r\n').encode())
            body.extend(b'\r\n')
        body.extend(f'--{boundary}--\r\n'.encode())
        require(len(body) <= 1048576, "request exceeds frozen gateway body limit")
        return f"multipart/form-data; boundary={boundary}", bytes(body)


class Document(HTMLParser):
    def __init__(self, body):
        super().__init__(convert_charrefs=True)
        self.forms = []
        self.form = None
        self.textarea = None
        self.select = None
        self.option = None
        self.logged_depth = 0
        self.logged_text = []
        self.text = []
        self.stylesheets = []
        # HTML input preprocessing normalizes literal source line endings,
        # before tokenization/character-reference decoding. Do not normalize
        # the decoded textarea value a second time (e.g. a literal &#13;).
        html = body.decode("utf-8", errors="strict").replace('\r\n', '\n').replace('\r', '\n')
        self.feed(html)
        self.close()
        require(self.form is None and self.textarea is None and self.select is None, "incomplete form HTML")

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "link" and "stylesheet" in a.get("rel", "").lower().split() and a.get("href"):
            self.stylesheets.append(a["href"])
        if tag == "div":
            if self.logged_depth:
                self.logged_depth += 1
            elif a.get("id") == "loggedas":
                self.logged_depth = 1
        if tag == "form":
            require(self.form is None, "nested form")
            self.form = Form(a)
        elif self.form is not None:
            name = a.get("name")
            if tag == "input" and name and "disabled" not in a:
                typ = a.get("type", "text").lower()
                if typ not in ("file", "submit", "reset", "button", "image") and (typ not in ("checkbox", "radio") or "checked" in a):
                    self.form.pairs.append((name, a.get("value", "on" if typ in ("checkbox", "radio") else "")))
            elif tag == "textarea":
                self.textarea = (name if "disabled" not in a else None, [])
            elif tag == "select":
                self.select = (name if "disabled" not in a else None, "multiple" in a, [])
            elif tag == "option" and self.select is not None:
                self.option = (a, [])

    def handle_endtag(self, tag):
        if tag == "div" and self.logged_depth:
            self.logged_depth -= 1
        if self.form is None:
            return
        if tag == "textarea" and self.textarea is not None:
            name, pieces = self.textarea
            if name:
                # HTML parsing ignores exactly the first LF immediately after a
                # textarea start tag. Rails TextArea deliberately prefixes it.
                # Keep remaining newlines, spaces, entities and Unicode.
                self.form.pairs.append((name, "".join(pieces).removeprefix('\n')))
            self.textarea = None
        elif tag == "option" and self.option is not None:
            a, pieces = self.option
            if "disabled" not in a:
                self.select[2].append((a.get("value", "".join(pieces)), "selected" in a))
            self.option = None
        elif tag == "select" and self.select is not None:
            name, multi, choices = self.select
            if name:
                self.form.options[name] = {v for v, _ in choices}
                picked = [v for v, selected in choices if selected]
                if not multi and not picked and choices:
                    picked = [choices[0][0]]
                if not multi and picked:
                    picked = picked[-1:]
                self.form.pairs.extend((name, v) for v in picked)
            self.select = None
        elif tag == "form":
            self.forms.append(self.form)
            self.form = None

    def handle_data(self, data):
        self.text.append(data)
        if self.logged_depth:
            self.logged_text.append(data)
        if self.textarea is not None:
            self.textarea[1].append(data)
        if self.option is not None:
            self.option[1].append(data)

    def pick(self, predicate):
        forms = [f for f in self.forms if predicate(f)]
        require(len(forms) == 1, "expected unique business form")
        return forms[0]

    def logged_in(self, login):
        # Real Redmine view renders authenticated username inside #loggedas.
        return login in " ".join(self.logged_text).split()


@dataclass
class Result:
    status: int
    target: str
    body: bytes
    headers: Message
    request_id: str


class CookieResponse:
    def __init__(self, headers):
        self.headers = headers

    def info(self):
        return self.headers


class TransportConnectError(OSError):
    """Only a verified in-network worker's connection failure."""


class TransportReadError(http.client.HTTPException):
    """Transport reached an endpoint but response was incomplete/invalid."""


@dataclass
class WireResponse:
    version: int
    status: int
    headers: Message
    body: bytes
    peer: tuple


def decode_transport_reply(reply, host, port):
    require(isinstance(reply,dict),'invalid worker reply')
    kind=reply.get('kind')
    if kind!='ok':
        require(set(reply)=={'kind','exception_type'} and isinstance(reply.get('exception_type'),str),'invalid worker error receipt')
        if kind=='connect_error':raise TransportConnectError('worker verified connect failure')
        if kind=='read_or_protocol_error':raise TransportReadError('worker read or protocol failure')
        if kind=='deadline_error':raise GateError('worker absolute deadline reached')
        raise GateError('worker transport policy rejected')
    require(set(reply)=={'kind','version','status','headers','body_b64','peer','no_default_routes','isolated_routes_verified'} and reply['no_default_routes'] is True and reply['isolated_routes_verified'] is True,'invalid success receipt')
    require(type(reply['version']) is int and type(reply['status']) is int and 100<=reply['status']<=599,'invalid worker HTTP status/version')
    require(reply['peer']==[host,port],'worker physical peer mismatch')
    require(isinstance(reply['headers'],list) and len(reply['headers'])<=128,'invalid worker header list')
    headers=Message()
    for pair in reply['headers']:
        require(isinstance(pair,list) and len(pair)==2 and all(isinstance(x,str) for x in pair) and not any(c in pair[0]+pair[1] for c in '\r\n'),'invalid worker header pair')
        headers.add_header(pair[0],pair[1])
    require(isinstance(reply['body_b64'],str) and len(reply['body_b64'])<=((MAX_BODY+2)//3)*4,'worker body envelope too large')
    try:raw=base64.b64decode(reply['body_b64'],validate=True)
    except (ValueError,TypeError):raise GateError('invalid worker base64 body') from None
    require(len(raw)<=MAX_BODY,'worker raw response too large')
    return WireResponse(reply['version'],reply['status'],headers,raw,tuple(reply['peer']))


class Client:
    def __init__(self, authority, port, mode, record, deadline=None, *, dial_host, transport):
        require(re.fullmatch(r"a31-[a-f0-9]{16}\.test:3000", authority) is not None, "invalid logical origin")
        require(mode in ("direct","proxy") and type(port) is int and port==(3000 if mode=="direct" else 8080), "invalid internal service port")
        self.dial_host=str(ipaddress.IPv4Address(dial_host));require(callable(transport),"in-network transport required");self.transport=transport
        self.origin = "http://" + authority
        self.authority = authority
        self.port = port
        self.mode = mode
        self.record = record
        self.cookies = http.cookiejar.CookieJar()
        self.ids = set()
        self.deadline = deadline

    def target(self, ref, base="/"):
        require(isinstance(ref, str) and not any(ord(c) < 32 for c in ref), "invalid URL")
        parsed = url.urlsplit(url.urljoin(self.origin + base, ref))
        require(parsed.scheme == "http" and parsed.netloc == self.authority, "cross-origin redirect/action prohibited")
        return url.urlunsplit(("", "", parsed.path or "/", parsed.query, ""))

    def request(self, method, target, *, body=None, content_type=None, referer=None, health_host=None, api_credentials=None, static=False):
        target = self.target(target)
        require(method in {"GET", "HEAD", "POST"}, "unsupported A3.1 HTTP method")
        require(health_host is None or (self.mode == "direct" and method == "GET" and target == "/healthz" and health_host == self.authority.split(":")[0]), "invalid health probe Host")
        require(api_credentials is None or (method=="GET" and re.fullmatch(r"/issues/[1-9][0-9]*\.json",target)), "API credentials only for known issue read")
        require(not static or (method=="GET" and url.urlsplit(target).path.startswith("/assets/")), "invalid static asset request")
        logical = self.origin + target
        req = urllib.request.Request(logical, method=method)
        self.cookies.add_cookie_header(req)
        headers = {"Host": health_host or self.authority, "Accept": "text/html,application/xhtml+xml,*/*;q=0.8", "User-Agent": "PulseGate-A31-form-client/1", "Accept-Encoding": "identity", "Connection": "close"}
        if health_host is None and api_credentials is None and req.has_header("Cookie"):
            headers["Cookie"] = req.get_header("Cookie")
        if api_credentials is not None:
            headers["Authorization"] = "Basic " + base64.b64encode((api_credentials[0]+":"+api_credentials[1]).encode()).decode("ascii")
            headers["Accept"] = "application/json"
        if body is not None:
            require(method == "POST" and content_type and referer and len(body) <= 1048576, "invalid form request")
            headers.update({"Content-Type": content_type, "Content-Length": str(len(body)), "Origin": self.origin, "Referer": self.origin + self.target(referer)})
        elif method == "POST":
            raise ValueError("refuse POST without a form body")
        timeout=15
        if self.deadline is not None:
            remaining=self.deadline-time.monotonic(); require(remaining>0,"business deadline reached"); timeout=min(timeout,remaining)
        started = time.monotonic_ns()
        reply=self.transport(self.mode,method,target,headers,body,timeout)
        response=decode_transport_reply(reply,self.dial_host,self.port)
        require(response.version == 11, "unexpected HTTP version")
        raw = response.body
        require(len(raw) <= MAX_BODY, "response body too large")
        cl = response.headers.get_all("Content-Length", [])
        te = response.headers.get_all("Transfer-Encoding", [])
        require(not te or (len(te)==1 and te[0].strip().lower()=="chunked" and not cl),"ambiguous/unsupported response transfer framing")
        if method != "HEAD" and response.status not in (204, 304):
            require(not cl or (len(cl) == 1 and cl[0].isdigit() and int(cl[0]) == len(raw)), "short/inconsistent Content-Length response")
        rid = response.headers.get_all("X-Request-Id", [])
        if static and self.mode=="direct" and not rid:
            request_id=None # Rack::Static may respond before RequestId middleware
        else:
            require(len(rid) == 1 and ID_RE.fullmatch(rid[0]) is not None and rid[0] not in self.ids, "missing/invalid/duplicate request ID")
            request_id=rid[0]; self.ids.add(request_id)
        if health_host is None and api_credentials is None:
            self.cookies.extract_cookies(CookieResponse(response.headers), req)
        loc = response.headers.get_all("Location", [])
        safe_location = None
        if loc:
            require(len(loc) == 1, "duplicate Location")
            # Never expose or follow cross-origin Location; preserve failure gate, not URL.
            try:
                safe_location = url.urlsplit(self.target(loc[0], target)).path
            except ValueError:
                self.record({"mode": self.mode, "method": method, "path": url.urlsplit(target).path, "status": response.status, "request_id": request_id, "location": "CROSS_ORIGIN_REJECTED", "body_bytes": len(raw), "body_sha256": hashlib.sha256(raw).hexdigest()})
                raise
        self.record({"mode": self.mode, "dial_host": self.dial_host, "dial_port": self.port, "actual_peer": list(response.peer), "transport": "isolated-network-worker", "worker_no_default_routes": True, "worker_isolated_routes_verified": True, "host": headers["Host"], "method": method, "path": url.urlsplit(target).path, "status": response.status, "request_id": request_id, "location_path": safe_location, "request_bytes": len(body or b""), "body_bytes": len(raw), "body_sha256": hashlib.sha256(raw).hexdigest(), "cookies_present": bool(headers.get("Cookie")), "set_cookie_count": len(response.headers.get_all("Set-Cookie", [])), "elapsed_ns": time.monotonic_ns() - started, "static_asset":static, "api_read":api_credentials is not None})
        return Result(response.status, target, raw, response.headers, request_id)

    def follow(self, result):
        for _ in range(8):
            if result.status not in (301, 302, 303, 307, 308):
                return result
            require(result.status in (302, 303), "refuse non-302/303 redirect (no replay)")
            location = result.headers.get_all("Location", [])
            require(len(location) == 1, "redirect missing Location")
            result = self.request("GET", self.target(location[0], result.target))
        raise ValueError("too many redirects")

    def page(self, target):
        result = self.follow(self.request("GET", target))
        require(result.status == 200, "business page status not 200")
        return result, Document(result.body)

    def submit(self, source, form, overrides, expected_path):
        action = self.target(form.attrs.get("action", ""), source.target)
        require(url.urlsplit(action).path == expected_path, "unexpected business form action")
        ctype, body = form.encode(overrides)
        return self.request("POST", action, body=body, content_type=ctype, referer=source.target)
