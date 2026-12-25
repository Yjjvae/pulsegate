#!/usr/bin/env python3
"""Real Playwright A3.2 fresh-context session; only fixed login/logout and reads."""
from pathlib import Path
from collections import Counter
import argparse, base64, hashlib, importlib.metadata, json, os, re, signal, stat, sys, time
from urllib.parse import urlsplit, parse_qsl, urljoin
from browser_contract import (require,sha,same_origin,path_only,static_path,primary_receipt,
    PW_VERSION,CHROME_VERSION,BROWSERS_JSON_SHA,MAX_EVENTS,TRUE_KEYS,private_v4)
from network_guard import NetworkAudit,actual_isolated_routes
from a32_fixture import Bindings,fixture_spec,MODES
from a32_browser_contract import SEQUENCE,project_location
from a32_oracle import RID_RE,assert_viewer_protected_content_absent
def query_kind(p,method,url):
    if not same_origin(p['origin'],url):return None
    u=urlsplit(url);path=u.path or '/'
    if not re.fullmatch(r'/[A-Za-z0-9._~/-]{0,239}',path) or any(x in ('.','..') for x in path.split('/')) or u.fragment:return None
    if method=='POST':return 'absent' if path in ('/login','/logout') and not u.query and '?' not in url else None
    if method not in ('GET','HEAD'):return None
    if path=='/login' and u.query:
        try:
            q=parse_qsl(u.query,strict_parsing=True,keep_blank_values=True,encoding='utf-8',errors='strict',max_num_fields=2)
            return 'exact_back_url' if q==[('back_url',p['origin']+'/my/account')] else 'exact_home_back_url' if q==[('back_url',p['origin']+'/')] else None
        except (ValueError,UnicodeError):return None
    if path in ('/','/login','/logout','/my/account','/my/page'):
        return 'absent' if not u.query and '?' not in url else None
    if p['actor']=='viewer' and path in p['issue_paths']:
        return 'absent' if not u.query and '?' not in url else None
    if static_path(path):
        return 'static_version' if u.query and re.fullmatch(r'(?:v=)?[A-Za-z0-9._-]{1,128}',u.query) else 'absent' if not u.query else None
    return None

class Audit(NetworkAudit):
    def start(self,e):
        rid=self._request_id(e);req=e.get('request') or {};method,url=req.get('method'),req.get('url')
        require(type(method) is str and type(url) is str and query_kind(self.p,method,url) is not None,'a32_sent_request')
        prior=self.active.get(rid)
        if 'redirectResponse' in e:
            require(prior is not None,'orphan_redirect');self._response(prior,e['redirectResponse'])
            require(300<=prior['status']<400,'redirect_status');prior['terminal']='redirect'
        else:require(prior is None and rid not in self.seen,'reused_request_id')
        self.seen.add(rid);require(len(self.rows)<self.cap,'event_cap')
        row={'sequence':len(self.rows)+1,'network_id_digest':sha((self.p['marker']+':'+self.p['mode']+':'+self.p['actor']+':'+rid).encode()),
             'method':method,'path':path_only(url),'query_kind':query_kind(self.p,method,url),'response_seen':False,'peer_verified':False,'status':None,'terminal':None}
        self.rows.append(row);self.active[rid]=row
    def _response(self,row,response):
        require(query_kind(self.p,row['method'],response.get('url',''))==row['query_kind'],'cdp_query_kind')
        super()._response(row,response)
    def verify(self,receipts):
        super().verify(receipts)
        require(Counter((a['method'],a['path'],a['query_kind'],a['status']) for a in self.rows)==Counter((a['method'],a['path'],a['query_kind'],a['status']) for a in receipts),'query_receipt_bijection')
        chains={}
        for h in self.rows:chains.setdefault(h['network_id_digest'],[]).append(h)
        for c in chains.values():require([h['terminal'] for h in c]==['redirect']*(len(c)-1)+['finished'],'terminal_chain')
        post=[[(h['method'],h['path'],h['status'],h['terminal']) for h in c] for c in chains.values() if any(h['method']=='POST' for h in c)]
        require(post==[[('POST','/login',302,'redirect'),('GET','/my/page',200,'finished')],[('POST','/logout',302,'redirect'),('GET','/',302,'redirect'),('GET','/login',200,'finished')]],'auth_post_chain')

class Guard:
    def __init__(self,p,secret):
        self.p=p;self.secret=secret;self.tokens={};self.posts=[];self.post_receipts={}
    def permit(self,req):
        m,u=req.get('method'),req.get('url')
        if type(m) is not str or type(u) is not str or query_kind(self.p,m,u) is None:return False
        headers=req.get('headers')
        if type(headers) is not dict or any(k.lower() in ('authorization','x-redmine-api-key') for k in headers):return False
        if m!='POST':return query_kind(self.p,m,u)!='exact_home_back_url' or self.posts==['/login','/logout']
        path=urlsplit(u).path;expected=['/login','/logout']
        if len(self.posts)>=2 or path!=expected[len(self.posts)] or path not in self.tokens:return False
        vals=[v for k,v in headers.items() if k.lower()=='content-type']
        if len(vals)!=1 or vals[0].split(';')[0].strip().lower()!='application/x-www-form-urlencoded':return False
        try:
            raw=req.get('postData');require(type(raw) is str and 0<len(raw.encode())<=8192,'form_bytes')
            pairs=parse_qsl(raw,strict_parsing=True,keep_blank_values=True,max_num_fields=12);fields=dict(pairs)
            if len(fields)!=len(pairs) or fields.get('authenticity_token')!=self.tokens[path]:return False
        except Exception:return False
        if path=='/login':
            if not set(fields)<={'authenticity_token','username','password','back_url','utf8','login','commit'} or fields.get('username')!=self.secret['username'] or fields.get('password')!=self.secret['password'] or fields.get('back_url'):return False
        else:
            if not set(fields)<={'authenticity_token','utf8','commit','logout'}:return False
        proof={}
        for k,want in [('origin',self.p['origin']),('referer',self.p['origin']+path),('host',urlsplit(self.p['origin']).netloc)]:
            v=[x for n,x in headers.items() if n.lower()==k]
            if len(v)>1 or (v and v[0]!=want):return False
            proof[k+'_header']='exact' if v else 'not_observed'
        self.tokens.pop(path);self.posts.append(path);self.post_receipts[path]={'csrf_matches_dom':True,**proof}
        return True

def preflight(p,s):
    require(set(p)=={'schema','marker','mode','actor','origin','expected_ipv4','expected_port','expected_subnet','worker_ipv4','worker_iface','worker_uid','worker_gid','gateway_binary_sha256','source_commit','source_tree','image_manifest','image_config','bindings','issue_paths',*TRUE_KEYS},'proof_keys')
    require(p['schema']=='a32-browser-v1' and p['mode'] in MODES and p['actor'] in ('writer','viewer'),'proof_scope')
    b=Bindings(**p['bindings']);b.validate()
    require(p['marker']==b.marker and p['origin']=='http://'+b.marker+'.test:3000' and p['source_commit']=='2c695443a9acc9a338aa02ebf42b1cd8b8c5b55c' and p['source_tree']=='be4a67804c30012baf2462c3efdeb7f232973cc1','proof_source')
    require(p['image_manifest']=='sha256:51d31fdfacb0cff99a1a724152e34ae408d2bd4e7da310ff157450f49261cc59' and p['image_config']=='sha256:17c62ea0e231dc5999c470e5e0352549803953d2044b4b17c4cd2f56b4c1df88','proof_image')
    require(re.fullmatch(r'[a-f0-9]{64}',p['gateway_binary_sha256']) and all(p[k] is True for k in TRUE_KEYS),'proof_isolation')
    require(private_v4(p['expected_ipv4']) and private_v4(p['worker_ipv4']) and p['expected_port']==(3000 if p['mode']=='direct' else 8080),'peer')
    import ipaddress
    net=ipaddress.IPv4Network(p['expected_subnet'],strict=True);require(net.prefixlen>=16 and all(ipaddress.IPv4Address(p[k]) in net and ipaddress.IPv4Address(p[k]) not in (net.network_address,net.broadcast_address) for k in ('expected_ipv4','worker_ipv4')) and p['expected_ipv4']!=p['worker_ipv4'],'owned_peer')
    require(p['issue_paths']==[f"/issues/{b.issues[p['mode']+'-open-a']}",f"/issues/{b.issues[p['mode']+'-hidden']}"],'issue_scope')
    require(set(s)=={'username','password'} and s['username']==b.marker+'-'+p['actor'] and type(s['password']) is str and 16<=len(s['password'])<=200 and s['password'].isascii(),'secret_scope')
    require(os.getuid()==os.geteuid()==p['worker_uid'] and 1000<=os.getuid()<=65535 and os.getgid()==os.getegid()==p['worker_gid'],'actual_uid_gid')
    slot=p['mode']+'-'+p['actor']; home=Path('/tmp/a32-home-'+slot)
    require(os.environ.get('HOME')==str(home) and home.is_dir() and not home.is_symlink() and home.stat().st_uid==os.getuid() and stat.S_IMODE(home.stat().st_mode)==0o700,'private_home')
    require(not Path('/var/run/docker.sock').exists() and os.statvfs('/').f_flag&os.ST_RDONLY,'readonly_no_daemon')
    status=dict(line.split(':',1) for line in Path('/proc/self/status').read_text().splitlines() if ':' in line)
    require(int(status['CapEff'].strip(),16)==0 and status['NoNewPrivs'].strip()=='1' and status['Seccomp'].strip()=='2','actual_caps_seccomp')
    actual_isolated_routes(p)
    require(sys.version_info[:2]==(3,12) and all(importlib.metadata.version(k)==v for k,v in {'playwright':'1.62.0','greenlet':'3.5.5','pyee':'13.0.1','typing_extensions':'4.16.0'}.items()),'driver_versions')
    return b

def run_browser(p,s,b):
    import playwright
    from playwright.sync_api import sync_playwright
    require(sha((Path(playwright.__file__).parent/'driver/package/browsers.json').read_bytes())==BROWSERS_JSON_SHA,'browser_bundle')
    origin=p['origin'];mode=p['mode'];actor=p['actor']
    guard=Guard(p,s);network=Audit(p,MAX_EVENTS);events=[];blocked=[];failed=[];trace=[];visibility=[];sealed=False
    def screen(req):
        if sealed or query_kind(p,req.method,req.url) is None:blocked.append('request')
    def received(res):
        if len(events)>=MAX_EVENTS:blocked.append('limit')
        else:events.append(res)
    def fail(_):failed.append('failed')
    def receipt(res):
        x=primary_receipt(res,p,optional_rid=(mode=='direct' and static_path(path_only(res.url))))
        require(query_kind(p,res.request.method,res.url) is not None and (x['rid'] is None or RID_RE.fullmatch(x['rid'])),'receipt_query_rid')
        return dict(x,query_kind=query_kind(p,res.request.method,res.url),static=static_path(x['path']))
    def identity(page,expected):
        a=page.locator('#loggedas a')
        if expected:require(a.count()==1 and a.inner_text().strip()==s['username'],'dom_identity')
        else:require(a.count()==0,'dom_logged_out')
    def primary(label,res,identity_ok,csrf_ok):
        x=receipt(res);rule=next(k for k in SEQUENCE if k[0]==label)
        require((x['method'],x['path'],x['status'],identity_ok,csrf_ok)==(rule[1],rule[2],rule[3],rule[5],rule[6]) and x['query_kind']=='absent' and x['rid'] is not None,'primary_sequence')
        query='exact_back_url' if label in ('protected-before','protected-after-logout') else 'absent' if rule[4] is None else 'empty'
        loc=project_location(b,res.header_value('location'),rule[4],query)
        trace.append({'mode':mode,'actor':actor,'step':label,'method':x['method'],'path':x['path'],'status':x['status'],**loc,'request_query_absent':True,'identity_verified':identity_ok,'csrf_form_or_submission_verified':csrf_ok,'same_origin':True,'actual_browser_network_verified':True,'no_basic_or_api_key':True,'rid':x['rid']})
    def form_token(page,selector,path):
        form=page.locator(selector);require(form.count()==1 and urljoin(page.url,form.get_attribute('action') or '')==origin+path,'actual_form')
        tok=form.locator('input[name="authenticity_token"]');require(tok.count()==1,'actual_csrf')
        token=tok.get_attribute('value');require(isinstance(token,str) and 0<len(token)<=1024,'actual_csrf')
        guard.tokens[path]=token;return form
    env={k:v for k,v in os.environ.items() if k.lower() not in ('http_proxy','https_proxy','all_proxy','no_proxy')}
    with sync_playwright() as pw:
        browser=pw.chromium.launch(channel='chromium',headless=True,chromium_sandbox=True,env=env,args=['--disable-background-networking','--no-proxy-server','--host-resolver-rules=MAP '+urlsplit(origin).netloc+' '+p['expected_ipv4']+':'+str(p['expected_port'])+', MAP * ^NOTFOUND'])
        try:
            require(browser.version==CHROME_VERSION,'browser_version')
            ctx=browser.new_context(service_workers='block',accept_downloads=False)
            try:
                ctx.set_default_timeout(15000);ctx.set_default_navigation_timeout(20000)
                ctx.on('request',screen);ctx.on('response',received);ctx.on('requestfailed',fail)
                page=ctx.new_page();cdp=ctx.new_cdp_session(page)
                def callback(fn):
                    def cb(e):
                        try:fn(e)
                        except Exception:blocked.append('cdp_audit')
                    return cb
                for event,fn in [('Network.requestWillBeSent',network.start),('Network.responseReceived',network.response),('Network.loadingFinished',network.finish),('Network.loadingFailed',network.fail)]:cdp.on(event,callback(fn))
                cdp.send('Network.enable');cdp.send('Network.setCacheDisabled',{'cacheDisabled':True});cdp.send('Network.setBypassServiceWorker',{'bypass':True})
                def paused(e):
                    try:ok=not sealed and guard.permit(e['request'])
                    except Exception:ok=False
                    if ok:cdp.send('Fetch.continueRequest',{'requestId':e['requestId']})
                    else:blocked.append('blocked');cdp.send('Fetch.failRequest',{'requestId':e['requestId'],'errorReason':'BlockedByClient'})
                cdp.on('Fetch.requestPaused',paused);cdp.send('Fetch.enable',{'patterns':[{'urlPattern':'*','requestStage':'Request'}]})
                def extra(pg):blocked.append('extra_page');pg.close()
                ctx.on('page',extra)
                def protected(label):
                    with page.expect_response(lambda r:r.url==origin+'/my/account' and r.status==302 and r.request.method=='GET') as redir:
                        page.goto(origin+'/my/account',wait_until='load')
                    require(query_kind(p,'GET',page.url)=='exact_back_url' and path_only(page.url)=='/login','protected_redirect')
                    identity(page,False);primary(label,redir.value,False,False)
                protected('protected-before')
                res=page.goto(origin+'/login',wait_until='load');identity(page,False)
                form=form_token(page,'#login-form form','/login')
                primary('login-form',res,False,True)
                page.locator('#username').fill(s['username']);page.locator('#password').fill(s['password'])
                with page.expect_response(lambda r:r.url==origin+'/login' and r.request.method=='POST') as post:page.locator('#login-submit').click()
                page.wait_for_url(origin+'/my/page',wait_until='load');identity(page,True)
                require('/login' in guard.post_receipts,'actual_login_form_submission');primary('login-submit',post.value,False,True)
                res=page.goto(origin+'/my/account',wait_until='load');identity(page,True);primary('account',res,True,False)
                res=page.reload(wait_until='load');identity(page,True);primary('refresh',res,True,False)
                if actor=='viewer':
                    for index,path in enumerate(p['issue_paths']):
                        res=page.goto(origin+path,wait_until='load');identity(page,True)
                        x=receipt(res);require(x['status']==(200 if index==0 else 403) and x['rid'] is not None and x['query_kind']=='absent','viewer_status')
                        body=res.body();assert_viewer_protected_content_absent(b,body,res.header_value('content-type'))
                        assert_viewer_protected_content_absent(b,page.content().encode(),'text/html')
                        if index==0:
                            issue=fixture_spec(b.marker)['issues'][mode+'-open-a']
                            h=page.locator('.subject h3');d=page.locator('#issue_description_wiki')
                            require(h.count()==d.count()==1 and h.inner_text().strip()==issue['subject'] and d.inner_text().strip()==issue['description'],'viewer_dom_issue')
                        visibility.append({'mode':mode,'actor':'viewer','method':'GET','path':path,'status':x['status'],'request_query_absent':True,'same_origin':True,'actual_browser_network_verified':True,'authenticated_viewer_session_verified':True,'no_basic_or_api_key':True,'expected_visible_fields_match':index==0,'protected_content_absent':True,'rid':x['rid']})
                res=page.goto(origin+'/logout',wait_until='load');identity(page,True)
                form=form_token(page,'form[action="/logout"]','/logout');primary('logout-form',res,True,True)
                with page.expect_response(lambda r:r.url==origin+'/logout' and r.request.method=='POST') as post:
                    btn=form.locator('input[type="submit"],button[type="submit"]');require(btn.count()==1,'logout_submit_control');btn.click()
                # Fixed Redmine 6.1.7 WelcomeController also applies login_required:
                # actual logout POST Location=/, then GET / redirects to /login with
                # exact own root back_url. Do not pretend GET / reaches 200.
                page.wait_for_url(lambda u:query_kind(p,'GET',str(u))=='exact_home_back_url',wait_until='load')
                home=[x for x in events if x.url==origin+'/' and x.status==302]
                require(len(home)==1,'logout_home_redirect')
                dest=home[0].header_value('location')
                require(bool(dest) and query_kind(p,'GET',urljoin(origin+'/',dest))=='exact_home_back_url','logout_home_location')
                identity(page,False);require('/logout' in guard.post_receipts,'actual_logout_submission');primary('logout-submit',post.value,False,True)
                protected('protected-after-logout')
                deadline=time.monotonic()+3;quiet=None;previous=None
                while time.monotonic()<deadline:
                    current=(len(events),len(network.rows),len(network.active),len(blocked),len(failed))
                    if network.active or current!=previous:quiet=None
                    elif quiet is None:quiet=time.monotonic()
                    elif time.monotonic()-quiet>=.25:break
                    previous=current;page.wait_for_timeout(25)
                else:require(False,'network_quiet')
                sealed=True
                rows=[receipt(x) for x in events]
                require(not blocked and not failed and len(ctx.pages)==1 and guard.posts==['/login','/logout'],'browser_final_guard')
                ids=[x['rid'] for x in rows if x['rid'] is not None];require(len(ids)==len(set(ids)),'browser_rids_unique')
                allowed_status={200,204,302,303,304,403}
                require(all(x['status'] in allowed_status and (x['status']!=403 or (actor=='viewer' and x['path']==p['issue_paths'][1])) for x in rows),'browser_http_status')
                network.verify(rows)
            finally:sealed=True;ctx.close()
        finally:browser.close()
    require(not blocked and not failed and len(events)==len(rows),'close_bijection');network.verify(rows)
    return {'mode':mode,'actor':actor,'browser_version':CHROME_VERSION,'session':trace,'visibility':visibility,'form_proofs':guard.post_receipts,'http_receipts':rows,'network_audit':network.snapshot(),'browser_closed':True,'external_log_sql_pending':True}

def main():
    ap=argparse.ArgumentParser();ap.add_argument('--proof',type=Path,required=True);ap.add_argument('--proof-sha',required=True);ap.add_argument('--result',type=Path,required=True);ap.add_argument('--budget',type=int,required=True);a=ap.parse_args()
    phase='proof';signal.signal(signal.SIGALRM,lambda *_:(_ for _ in ()).throw(TimeoutError('deadline')))
    try:
        require(30<=a.budget<=240,'budget');signal.alarm(a.budget)
        raw=a.proof.read_bytes();require(len(raw)<=65536 and sha(raw)==a.proof_sha,'proof_hash');p=json.loads(raw)
        s=json.loads(sys.stdin.buffer.read(8193));b=preflight(p,s)
        slot=p['mode']+'-'+p['actor'];parent=Path('/tmp/a32-results-'+slot)
        require(a.result==parent/'session.json' and parent.resolve()==parent and not parent.is_symlink() and parent.stat().st_uid==os.getuid() and stat.S_IMODE(parent.stat().st_mode)==0o700,'result_scope')
        phase='browser';result=run_browser(p,s,b);result['proof_sha256']=a.proof_sha
        phase='result';payload=json.dumps(result,ensure_ascii=True,sort_keys=True,separators=(',',':'),allow_nan=False).encode()+b'\n'
        require(len(payload)<=524288,'result_bound')
        fd=os.open(a.result,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,'wb') as f:f.write(payload);f.flush();os.fsync(f.fileno())
        print(json.dumps({'rc':0,'result_sha256':sha(payload),'bytes':len(payload),'phase':'actual_browser_candidate_external_gates_pending'}));return 0
    except Exception as e:
        print(json.dumps({'rc':1,'phase':phase,'error_type':type(e).__name__}));return 1
    finally:signal.alarm(0)
if __name__=='__main__':sys.exit(main())
