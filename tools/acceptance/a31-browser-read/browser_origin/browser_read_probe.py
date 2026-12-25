#!/usr/bin/env python3
"""Candidate browser read worker; no deployment, no issue mutations."""
import argparse, base64, json, os, re, signal, stat, sys, time
from pathlib import Path
from urllib.parse import urljoin,urlsplit
from browser_contract import (
    GateError, require, sha, same_origin, path_only, request_allowed, RequestGuard, static_path,
    validate_contract, api_check, runtime_preflight, primary_receipt, strict_json,
    PW_VERSION, CHROME_VERSION, BROWSERS_JSON_SHA, MAX_EVENTS,
)
from network_guard import NetworkAudit

def run_browser(p, s, result):
    import playwright
    from playwright.sync_api import sync_playwright
    meta = Path(playwright.__file__).parent / "driver/package/browsers.json"
    require(sha(meta.read_bytes()) == BROWSERS_JSON_SHA, "browser_bundle_manifest")
    origin = p["origin"]
    events, failed, blocked = [], [], []
    result.update(primary={}, browser_checks_pass=False, requires_external_log_sql_gate=True,
                  a31_full_pass=False, issue_business_mutations=None, issue_write_http_allowed=False, multi_instance=False)

    guard = RequestGuard(origin,p["seed_id"],s)
    sealed=False
    network=NetworkAudit(p,MAX_EVENTS)
    def screen_sent(req):
        # Independent post-admission audit of browser events; not a substitute
        # for pre-send CDP Fetch guard.
        if sealed or not request_allowed(origin, req.method, req.url,p["seed_id"]):
            blocked.append("unexpected_browser_request_event")

    def on_response(res):
        if len(events) < MAX_EVENTS:
            events.append(res)
        else:
            blocked.append("event_limit")

    def on_failed(req):
        if len(failed) < MAX_EVENTS:
            failed.append({"method":req.method,"path":path_only(req.url) if
                           request_allowed(origin,req.method,req.url,p["seed_id"]) else "<omitted>"})
        else:
            blocked.append("failure_event_limit")

    def expect_response(label, response, statuses, optional_rid=False):
        receipt = primary_receipt(response, p, optional_rid=optional_rid)
        require(receipt["status"] in statuses, "status_" + label)
        result["primary"][label] = receipt
        return response

    def identity(page):
        a = page.locator("#loggedas a")
        a.wait_for(state="visible")
        require(a.count() == 1 and a.inner_text().strip() == s["username"], "authenticated_ui")

    def issue_ui(page):
        identity(page)
        require(page.locator(".subject h3").count() == 1
                and page.locator(".subject h3").inner_text().strip() == s["subject"], "ui_subject")
        require(page.locator("#issue_description_wiki").count() == 1 and
                page.locator("#issue_description_wiki").inner_text().strip() == s["description"], "ui_description")

    env = dict(os.environ)
    for k in list(env):
        if k.lower() in {"http_proxy","https_proxy","all_proxy","no_proxy"}:
            env.pop(k, None)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chromium",headless=True, chromium_sandbox=True, env=env,
                   args=["--disable-background-networking","--no-proxy-server",
                         "--host-resolver-rules=MAP "+urlsplit(origin).netloc+" "+
                         p["expected_ipv4"]+":"+str(p["expected_port"])+", MAP * ^NOTFOUND"])
        try:
            require(browser.version == CHROME_VERSION, "actual_browser_version")
            result["browser_version"] = browser.version
            ctx = browser.new_context(service_workers="block", accept_downloads=False)
            try:
                ctx.set_default_timeout(15000)
                ctx.set_default_navigation_timeout(20000)
                ctx.on("request", screen_sent)
                ctx.on("response", on_response)
                ctx.on("requestfailed", on_failed)
                page = ctx.new_page()
                # Playwright route() only guarantees the initial redirect URL.
                # One real page CDP request-stage interceptor checks each hop,
                # without modifying URL, method, headers, body, or response.
                cdp = ctx.new_cdp_session(page)
                def audit_callback(fn):
                    def call(event):
                        try:
                            fn(event)
                        except GateError as e:
                            blocked.append("cdp_network_audit")
                            result["network_audit_error"]=str(e)
                        except Exception as e:
                            blocked.append("cdp_network_audit")
                            result["network_audit_error_type"]=type(e).__name__
                    return call
                for name,fn in (
                    ("Network.requestWillBeSent",network.start),
                    ("Network.responseReceived",network.response),
                    ("Network.loadingFinished",network.finish),
                    ("Network.loadingFailed",network.fail)):
                    cdp.on(name,audit_callback(fn))
                cdp.send("Network.enable")
                cdp.send("Network.setCacheDisabled", {"cacheDisabled":True})
                cdp.send("Network.setBypassServiceWorker", {"bypass":True})
                def paused(event):
                    req=event["request"]
                    if not sealed and guard.permit(req):
                        cdp.send("Fetch.continueRequest",{"requestId":event["requestId"]})
                    else:
                        blocked.append("external_or_unapproved_or_duplicate_write")
                        cdp.send("Fetch.failRequest",{"requestId":event["requestId"],
                                                      "errorReason":"BlockedByClient"})
                cdp.on("Fetch.requestPaused",paused)
                cdp.send("Fetch.enable",{"patterns":[{"urlPattern":"*","requestStage":"Request"}]})
                def unexpected_page(other):
                    blocked.append("unexpected_page")
                    other.close()
                ctx.on("page",unexpected_page)
                result["phase"] = "login"
                expect_response("login_get", page.goto(origin+"/login",wait_until="load"), (200,))
                require(page.locator('#login-form input[name="authenticity_token"]').count() == 1, "actual_csrf_form")
                page.locator("#username").fill(s["username"])
                page.locator("#password").fill(s["password"])
                with page.expect_response(lambda r: same_origin(origin,r.url) and
                        path_only(r.url)=="/login" and r.request.method=="POST") as post:
                    page.locator("#login-submit").click()
                lp=expect_response("login_post",post.value,(302,))
                loc=lp.header_value("location")
                require(bool(loc) and urljoin(lp.url,loc)==origin+"/my/page","login_redirect_my_page")
                page.wait_for_url(origin+"/my/page",wait_until="load")
                require(page.url==origin+"/my/page","login_final_page")
                identity(page)
                result["phase"] = "account_and_seed"
                expect_response("account",page.goto(origin+"/my/account",wait_until="load"),(200,))
                identity(page)
                issue_path = "/issues/" + str(p["seed_id"])
                expect_response("seed_ui",page.goto(origin+issue_path,wait_until="load"),(200,))
                issue_ui(page)
                expect_response("reload",page.reload(wait_until="load"),(200,))
                issue_ui(page)
                result["phase"] = "css"
                links = page.locator('link[rel~="stylesheet"]').all()
                urls=[]
                for link in links:
                    v=link.get_attribute("href")
                    if v:
                        u=urljoin(page.url,v)
                        if same_origin(origin,u) and re.search(r"/application(?:-[a-f0-9]+)?\.css$",path_only(u)):
                            urls.append(u)
                require(len(set(urls))==1,"actual_application_stylesheet")
                css = [r for r in events if r.url==urls[0] and r.status==200]
                require(bool(css),"css_network_response")
                r=expect_response("css",css[-1],(200,),optional_rid=(p["mode"]=="direct"))
                require((r.header_value("content-type") or "").split(";")[0]=="text/css","css_type")
                body=r.body()
                require(0<len(body)<=5*1024*1024,"css_bytes")
                result["css"]={"length":len(body),"sha256":sha(body),"path":path_only(r.url)}
                del body
                result["phase"] = "browser_api_basic_auth"
                # Redmine 6.1.7 API auth does not use session cookies. This is a real
                # same-origin browser fetch with synthetic Basic credentials, not a forged Host.
                api_path=issue_path+".json"
                token=base64.b64encode((s["username"]+":"+s["password"]).encode("ascii")).decode("ascii")
                with page.expect_response(lambda r: same_origin(origin,r.url) and
                        path_only(r.url)==api_path and r.request.method=="GET") as got:
                    obj=page.evaluate("""async ([path, token]) => {
                         const r = await fetch(path, {headers:{Authorization:'Basic '+token},
                           credentials:'omit', redirect:'error', cache:'no-store'});
                         if (r.status !== 200) return null;
                         return await r.json();
                    }""",[api_path,token])
                api_response=expect_response("api",got.value,(200,))
                require((api_response.header_value("content-type") or "").split(";")[0].strip()=="application/json","api_content_type")
                require(api_check(obj,p,s),"api_semantic_seed")
                del obj,token
                result["phase"]="network_audit"
                settle=time.monotonic()+3
                quiet=None
                previous=None
                while time.monotonic()<settle:
                    current=(len(events),len(failed),len(blocked),len(network.rows),
                             len(network.active),sum(row["terminal"] is not None for row in network.rows))
                    now=time.monotonic()
                    if network.active or current!=previous:
                        quiet=None
                    elif quiet is None:
                        quiet=now
                    elif now-quiet>=0.25:
                        break
                    previous=current
                    page.wait_for_timeout(25)
                else:
                    raise GateError("network_quiet_deadline")
                sealed=True
                result["network_audit"]=network.snapshot()
                require(not blocked,"blocked_request_seen")
                require(guard.login_posts==1 and len(ctx.pages)==1,"one_login_one_page")
                receipts=[]
                for response in events:
                    is_static=static_path(path_only(response.url))
                    receipt=primary_receipt(response,p,optional_rid=is_static and p["mode"]=="direct")
                    require(receipt["status"] in (200,204,302,303,304),"unexpected_browser_http")
                    receipts.append(receipt)
                result["http_receipts"]=receipts
                result["requestfailed"]=failed
                require(sum(x["method"]=="POST" and x["path"]=="/login" for x in receipts)==1,
                        "one_actual_login_response")
                require(all(x["method"] in ("GET","HEAD") or
                            (x["method"]=="POST" and x["path"]=="/login") for x in receipts),
                        "actual_read_only_requests")
                rids=[x["rid"] for x in receipts if x["rid"] is not None]
                require(len(rids)==len(set(rids)),"duplicate_browser_rid")
                require(not failed,"browser_request_failed")
                network.verify(receipts)
                result["phase"]="closing_browser"
            finally:
                sealed=True
                try:
                    ctx.close()
                finally:
                    result["network_audit"]=network.snapshot()
        finally:
            browser.close()
    # Any late response, blocked request, failed request or changed network
    # snapshot during closing invalidates the candidate result.
    result["network_audit"]=network.snapshot()
    require(not blocked and not failed and len(events)==len(receipts),"post_close_http_bijection")
    network.verify(receipts)
    result["browser_context_and_browser_closed"]=True
    result["phase"]="browser_read_complete_external_gates_pending"
    result["browser_checks_pass"]=True


def write_result(path, data):
    parent=path.parent
    require(parent.resolve()==Path("/results") and parent.stat().st_uid==os.geteuid()
            and stat.S_IMODE(parent.stat().st_mode)==0o700,"result_directory")
    require(re.fullmatch(r"browser-(direct|proxy)\.json",path.name) is not None,"result_name")
    payload=(json.dumps(data,ensure_ascii=True,sort_keys=True,indent=2)+"\n").encode()
    require(len(payload)<=262144,"result_limit")
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,"wb") as f:
        f.write(payload)
        f.flush()
        os.fsync(f.fileno())
    print(json.dumps({"browser_checks_pass":data.get("browser_checks_pass",False),
        "phase":data.get("phase"),"rc":data.get("rc"),"result_sha256":sha(payload),"bytes":len(payload)}))


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--authorized-isolated-run",action="store_true")
    ap.add_argument("--runtime-proof",required=True,type=Path)
    ap.add_argument("--proof-sha256",required=True)
    ap.add_argument("--result",required=True,type=Path)
    ap.add_argument("--budget-seconds",required=True,type=int)
    a=ap.parse_args()
    result={"phase":"admission","browser_checks_pass":False,"a31_full_pass":False,
            "requires_external_log_sql_gate":True,"issue_business_mutations":None,"issue_write_http_allowed":False}
    start=time.monotonic()
    try:
        require(a.authorized_isolated_run and 30<=a.budget_seconds<=300,"authorized_budget")
        require(re.fullmatch(r"[0-9a-f]{64}", a.proof_sha256) is not None,"proof_hash_syntax")
        require(a.runtime_proof.resolve()==Path("/inputs/runtime-proof.json"),
                "proof_path")
        require(a.runtime_proof.is_file() and not a.runtime_proof.is_symlink() and
                a.runtime_proof.stat().st_size<=4096,"proof_file")
        raw=a.runtime_proof.read_bytes()
        require(len(raw)<=4096 and sha(raw)==a.proof_sha256,"proof_hash")
        p=strict_json(raw)
        require(not sys.stdin.isatty(),"secret_stdin_only")
        secret=sys.stdin.buffer.read(8193)
        require(len(secret)<=8192,"secret_limit")
        s=strict_json(secret)
        del secret
        validate_contract(p,s)
        require(a.result==Path("/results/browser-"+p["mode"]+".json"),"result_identity")
        result.update(mode=p["mode"],proof_sha256=a.proof_sha256, logical_origin=p["origin"])
        signal.signal(signal.SIGALRM,lambda *_: (_ for _ in ()).throw(GateError("absolute_deadline")))
        signal.alarm(a.budget_seconds)
        try:
            result["phase"]="runtime_preflight"
            runtime_preflight(p)
            run_browser(p,s,result)
        finally:
            signal.alarm(0)
        result["rc"]=0
    except GateError as e:
        result.update(rc=1,browser_checks_pass=False,gate=str(e))
    except Exception as e:
        # Never print Playwright exception details: they can contain URLs/form data.
        result.update(rc=1,browser_checks_pass=False,error_type=type(e).__name__)
    result["elapsed_seconds"]=round(time.monotonic()-start,3)
    try:
        write_result(a.result,result)
    except Exception:
        print(json.dumps({"browser_checks_pass":False,"rc":1,"gate":"result_write_failed"}))
        return 1
    return result["rc"]


if __name__ == "__main__":
    sys.exit(main())

