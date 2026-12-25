"""Integration-specific pure gates. No Docker or browser started by importing."""
from pathlib import Path
from copy import deepcopy
from collections import Counter
import hashlib,ipaddress,json,os,re,sys

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE/'base_v10'))
sys.path.insert(0,str(HERE/'browser_origin'))
import run_a31 as v10
import browser_contract as bc

IMAGE='mcr.microsoft.com/playwright/python@'+bc.IMAGE
ORIGINAL_BROWSER='48674ed83107882ffce949b53ebe2d8b56cfcd135e5720cca4df9deb0299b245'
ORIGINAL_V10='ba4e4dcfc8e85c8d9f63918a09eca9df62114ca140ea0a1820847385b64cbdf2'
RUNTIME_FILES={'browser_contract.py','browser_read_probe.py','network_guard.py','worker-entry.sh','requirements.lock','WHEEL-SHA256SUMS'}
SECCOMP='browser-seccomp-v1.62.0.json'
PROOF='runtime-proof.json'
IDLE=['/bin/sh','-eu','-c','test "$(id -u)" -ge 1000; exec sleep 86400']
SAFE_RID=re.compile(r'[A-Za-z0-9._-]{1,128}\Z')

def require(ok,code):
    if not ok: raise v10.GateError(code)

def sha(b):return hashlib.sha256(b).hexdigest()

def verify_source_inputs():
    root=HERE/'base_v10'
    require(v10.digest(root/'SHA256SUMS')==ORIGINAL_V10,'v10 manifest mismatch')
    original={}
    for line in (root/'SHA256SUMS').read_text().splitlines():
        h,n=line.split('  ',1);require(n not in original and re.fullmatch('[a-f0-9]{64}',h),'v10 original manifest schema');original[n]=h
    require(set(original)=={'client.py','run_a31.py','seed.rb','plugin/init.rb','plugin/config/routes.rb','source.tar','test_a31.py','PLAN.md','transport_worker.py','python-image-lock.json','python-index.json','python-amd64-manifest.json'},'v10 original member set')
    require(original['source.tar']==v10.SOURCE_SHA and original['python-index.json']==v10.PYTHON_INDEX_SHA and original['python-amd64-manifest.json']==v10.PYTHON_MANIFEST_SHA,'v10 fixed origin pins')
    require(not (root/'PLAN.md').exists(),'public candidate must omit historical V10 PLAN')
    for n,h in original.items():
        if n=='PLAN.md':continue
        f=root/n;require(f.is_file() and not f.is_symlink() and v10.digest(f)==h,'v10 selected original mismatch')
    py=bc.strict_json((root/'python-image-lock.json').read_bytes());index=bc.strict_json((root/'python-index.json').read_bytes());amd=bc.strict_json((root/'python-amd64-manifest.json').read_bytes())
    c=[x for x in index['manifests'] if x.get('platform',{}).get('os')=='linux' and x.get('platform',{}).get('architecture')=='amd64']
    require(len(c)==1 and c[0]['digest']=='sha256:'+v10.PYTHON_MANIFEST_SHA and py['image']==v10.PYTHON_IMAGE and py['runtime_version_required']==v10.PYTHON_VERSION and py['platform']=='linux/amd64' and py['config_digest']==amd['config']['digest'] and py['layer_bytes_fetched']==0,'Python official image lock mismatch')
    plugin=root/'plugin';require(not plugin.is_symlink() and {str(x.relative_to(plugin)) for x in plugin.rglob('*')}=={'init.rb','config','config/routes.rb'} and all(not x.is_symlink() for x in plugin.rglob('*')),'v10 plugin exact members')
    origin=HERE/'browser_origin'
    require(v10.digest(origin/'SHA256SUMS')==ORIGINAL_BROWSER,'browser source manifest mismatch')
    rows={}
    for line in (origin/'SHA256SUMS').read_text().splitlines():
        h,n=line.split('  ',1)
        require(re.fullmatch(r'[A-Za-z0-9_.-]+',n) is not None and n not in rows and re.fullmatch('[a-f0-9]{64}',h),'browser original manifest schema')
        if n=='PLAN.md':require(not (origin/n).exists(),'public candidate must omit historical browser PLAN')
        else:require((origin/n).is_file() and not (origin/n).is_symlink() and v10.digest(origin/n)==h,'browser selected original mismatch')
        rows[n]=h
    require(set(rows)==RUNTIME_FILES|{'PLAN.md','browser-dependencies.json','render_worker.py','test_browser_contract.py','test_render_worker.py'},'browser source member mismatch')
    return rows

def replace_once(s,a,b):
    require(s.count(a)==1,'adapter source seam mismatch')
    return s.replace(a,b,1)

def worker_inputs(origin):
    """Deterministic narrow adapter: result and HOME in private per-mode tmpfs.
    Browser navigation, CDP and proof guards otherwise remain original bytes.
    """
    out={}
    for name in sorted(RUNTIME_FILES):
        out[name]=(origin/name).read_bytes()
    s=out['worker-entry.sh'].decode()
    for a,b in (
        ('export HOME=/tmp/a31-home XDG_CACHE_HOME=/tmp/a31-home/.cache','export HOME="/tmp/a31-home-$mode" XDG_CACHE_HOME="/tmp/a31-home-$mode/.cache"'),
        ('mkdir -m 700 "$HOME" /tmp/a31-pydeps','mkdir -m 700 "$HOME" "/tmp/a31-pydeps-$mode" "/tmp/a31-results-$mode"'),
        ('--target /tmp/a31-pydeps','--target "/tmp/a31-pydeps-$mode"'),
        ('export PYTHONPATH=/tmp/a31-pydeps','export PYTHONPATH="/tmp/a31-pydeps-$mode"'),
        ('--result "/results/browser-$mode.json"','--result "/tmp/a31-results-$mode/browser-$mode.json"')):
        s=replace_once(s,a,b)
    out['worker-entry.sh']=s.encode()
    s=out['browser_contract.py'].decode()
    s=replace_once(s,'    require(os.environ.get("HOME") == "/tmp/a31-home" and Path("/tmp/a31-home").is_dir()\n            and Path("/tmp/a31-home").stat().st_uid == os.geteuid(), "private_home")',
        '    expected_home=Path("/tmp/a31-home-"+p["mode"])\n    require(os.environ.get("HOME")==str(expected_home) and expected_home.is_dir() and not expected_home.is_symlink()\n            and expected_home.stat().st_uid==os.geteuid(), "private_home")')
    s=replace_once(s,'    "image_config", "worker_uid", "project_owns_all",','    "image_config", "worker_uid", "worker_gid", "project_owns_all",')
    s=replace_once(s,'    require(type(p["worker_uid"]) is int and 1000 <= p["worker_uid"] <= 65535, "uid")','    require(type(p["worker_uid"]) is int and 1000 <= p["worker_uid"] <= 65535, "uid")\n    require(type(p["worker_gid"]) is int and 1<=p["worker_gid"]<=65535,"gid")')
    s=replace_once(s,'    require(os.geteuid() == p["worker_uid"] and os.getuid() == p["worker_uid"], "actual_worker_uid")','    require(os.geteuid()==os.getuid()==p["worker_uid"] and os.getegid()==os.getgid()==p["worker_gid"],"actual_worker_uid_gid")')
    s=replace_once(s,'def login_form_ok(req, origin, secret, seed_id):','def login_form_ok(req, origin, secret, seed_id, expected_csrf):')
    s=replace_once(s,'    return not d.get("back_url")','    return not d.get("back_url") and isinstance(expected_csrf,str) and bool(expected_csrf) and d["authenticity_token"]==expected_csrf')
    s=replace_once(s,'        self.login_get_seen=False','        self.login_get_seen=False\n        self.form_token=None\n        self.login_submission=None')
    s=replace_once(s,'if self.login_posts!=0 or not login_form_ok(req,self.origin,self.secret,self.seed_id):','if self.login_posts!=0 or not login_form_ok(req,self.origin,self.secret,self.seed_id,self.form_token):')
    s=replace_once(s,'            self.login_posts+=1','''            header_proof={}
            for name,want in (("origin",self.origin),("referer",self.origin+"/login"),("host",urlsplit(self.origin).netloc)):
                vals=[v for k,v in req["headers"].items() if k.lower()==name]
                if len(vals)>1 or (vals and vals[0]!=want):return False
                header_proof[name+"_header"]="exact" if vals else "not_observed"
            self.login_submission={"csrf_matches_dom":True,**header_proof}
            self.form_token=None
            self.login_posts+=1''')
    s=replace_once(s,'status.get("NoNewPrivs","").strip() == "1", "actual_caps_no_new_privs")','status.get("NoNewPrivs","").strip() == "1" and status.get("Seccomp","").strip()=="2", "actual_caps_no_new_privs_seccomp")')
    out['browser_contract.py']=s.encode()
    s=out['browser_read_probe.py'].decode()
    s=replace_once(s,'    require(parent.resolve()==Path("/results") and parent.stat().st_uid==os.geteuid()',
        '    require(re.fullmatch(r"/tmp/a31-results-(direct|proxy)",str(parent.resolve())) is not None and not parent.is_symlink() and parent.stat().st_uid==os.geteuid()')
    s=replace_once(s,'    require(re.fullmatch(r"browser-(direct|proxy)\\.json",path.name) is not None,"result_name")','    require(path.name=="browser-"+parent.name.removeprefix("a31-results-")+".json","result_name")')
    s=replace_once(s,'        require(a.result==Path("/results/browser-"+p["mode"]+".json"),','        require(a.result==Path("/tmp/a31-results-"+p["mode"]+"/browser-"+p["mode"]+".json"),')
    s=replace_once(s,'                page.locator("#username").fill(s["username"])','                guard.form_token=page.locator(\'#login-form input[name="authenticity_token"]\').get_attribute("value")\n                require(isinstance(guard.form_token,str) and 0<len(guard.form_token)<=1024,"actual_csrf_nonempty")\n                page.locator("#username").fill(s["username"])')
    s=replace_once(s,'                require(guard.login_posts==1 and len(ctx.pages)==1,"one_login_one_page")','                require(guard.login_posts==1 and len(ctx.pages)==1 and guard.login_submission is not None,"one_login_one_page")\n                result["login_submission"]=guard.login_submission')
    out['browser_read_probe.py']=s.encode()
    # Read-only legitimate isolated-network route/UID proof; no network traffic.
    out['route_probe.py']=b'''import json,os,socket,sys
from network_guard import actual_isolated_routes
from browser_contract import require
p=json.loads(sys.stdin.read(4097))
require(set(p)=={"expected_subnet","worker_ipv4"},"route_probe_schema")
require(os.geteuid()==os.getuid() and 1000<=os.getuid()<=65535,"route_probe_uid")
names=[n for _,n in socket.if_nameindex() if n!="lo"]
require(len(names)==1,"route_probe_iface")
p["worker_iface"]=names[0]
actual_isolated_routes(p)
print(json.dumps({"uid":os.getuid(),"gid":os.getgid(),"iface":names[0],"verified":True}))
'''
    return out

def deps_lock():
    d=bc.strict_json((HERE/'browser_origin/browser-dependencies.json').read_bytes())
    require(d['image']['manifest_sha256']==bc.IMAGE.split(':')[1] and d['image']['config_sha256']==bc.IMAGE_CONFIG.split(':')[1] and d['image']['platform']=='linux/amd64','browser dependency image mismatch')
    return d

def verify_deps(root):
    d=deps_lock();require(root.is_absolute() and root.is_dir() and not root.is_symlink(),'dependency directory absent')
    wheels=root/'wheelhouse';sec=root/SECCOMP
    require(wheels.is_dir() and not wheels.is_symlink() and sec.is_file() and not sec.is_symlink(),'dependency layout')
    require({x.name for x in wheels.iterdir()}=={w['filename'] for w in d['wheels']},'wheel set mismatch')
    for w in d['wheels']:
        p=wheels/w['filename'];require(p.is_file() and not p.is_symlink() and p.stat().st_size==w['bytes'] and v10.digest(p)==w['sha256'],'wheel bytes mismatch')
    require(sec.stat().st_size==d['seccomp']['bytes'] and v10.digest(sec)==d['seccomp']['sha256'],'seccomp proof mismatch')
    obj=bc.strict_json(sec.read_bytes());require(obj['defaultAction']=='SCMP_ACT_ERRNO','seccomp default mismatch')
    return obj

def service(runtime):
    def bind(source,target):return {'type':'bind','source':str(source),'target':target,'read_only':True,'bind':{'create_host_path':False}}
    return {'image':IMAGE,'platform':'linux/amd64','pull_policy':'never','user':'pwuser','init':True,
            'read_only':True,'privileged':False,'cap_drop':['ALL'],'security_opt':['no-new-privileges:true','seccomp='+str(runtime/SECCOMP)],
            'ipc':'private','shm_size':'256m','tmpfs':['/tmp:rw,nosuid,nodev,size=768m,mode=1777'],
            'mem_limit':'2g','pids_limit':256,'cpus':2.0,'restart':'no','networks':['lab'],
            'working_dir':'/tmp','entrypoint':IDLE[:3],'command':[IDLE[3]],
            'volumes':[bind(runtime/'browser-inputs','/inputs'),bind(runtime/'browser-wheelhouse','/wheelhouse')],
            'logging':{'driver':'json-file','options':{'max-size':'20m','max-file':'2'}}}

def expected_mounts(runtime):
    return {('bind',str(runtime/'browser-inputs'),'/inputs',True),('bind',str(runtime/'browser-wheelhouse'),'/wheelhouse',True)}

def own_model(model,marker,gateway,runtime):
    raw=deepcopy(model);require(set(raw['services'])=={'app','db','gateway','client','browser'},'five-service topology')
    b=raw['services'].pop('browser');v10.validate_model(raw,marker,gateway,runtime)
    exp=service(runtime)
    require(b['image']==IMAGE and b['platform']=='linux/amd64' and b['pull_policy']=='never' and b['user']=='pwuser' and b.get('init') is True and b.get('read_only') is True and not b.get('privileged') and set(b.get('cap_drop',[]))=={'ALL'},'browser model restrictions')
    require(set(b['networks'])=={'lab'} and not any(b.get(x) for x in ('network_mode','ports','cap_add','devices','dns','env_file','environment','container_name','external_links','pid','extra_hosts')),'browser model unexpected network/resources')
    require(set(b['security_opt'])==set(exp['security_opt']) and b['ipc']=='private','browser model security')
    actual={(x['type'],x['source'],x['target'],x.get('read_only',False)) for x in b['volumes']}
    require(len(b['volumes'])==2 and actual==expected_mounts(runtime) and all(x.get('bind',{}).get('create_host_path') is False for x in b['volumes']),'browser model mounts')
    require(b['entrypoint']==exp['entrypoint'] and b['command']==exp['command'] and b['working_dir']=='/tmp','browser idle command')
    require(b['logging']['driver']=='json-file','browser model logging')
    # Compose normalized byte strings/int or source units; exact live inspect is mandatory too.
    require(str(b['shm_size']).lower() in {'256m','268435456'} and str(b['mem_limit']).lower() in {'2g','2147483648'} and b['pids_limit']==256 and float(b['cpus'])==2.0 and b['restart']=='no','browser model resource bounds')
    require(b['tmpfs']==exp['tmpfs'],'browser model tmpfs')
    return True

def browser_running(runtime,marker,nid,subnet,fields,seccomp):
    # Narrow inspect projections only (no Env).
    net=fields['network'];ports=fields['ports'];cfg=fields['host'];mounts=fields['mounts']
    require(set(net)=={marker+'_lab'} and net[marker+'_lab']['NetworkID']==nid,'browser live network identity')
    ep=net[marker+'_lab'];sn=ipaddress.IPv4Network(subnet)
    ip=ipaddress.IPv4Address(ep['IPAddress'])
    require(ip in sn and ip not in (sn.network_address,sn.broadcast_address) and ep['IPPrefixLen']==sn.prefixlen and not any(ep.get(k) for k in ('Gateway','IPv6Gateway','GlobalIPv6Address')),'browser live isolated peer')
    require(not any((ports or {}).values()) and not cfg['bindings'] and cfg['publish_all'] is False,'browser live no ports')
    require(cfg['user']=='pwuser' and cfg['readonly'] is True and cfg['privileged'] is False and not cfg['devices'] and not cfg['capadd'] and not cfg['dns'] and set(cfg['capdrop'])=={'ALL'},'browser live caps/user/root')
    require(cfg['ipc']=='private' and cfg['shm']==256*1024**2 and cfg['memory']==2*1024**3 and cfg['pids']==256 and cfg['cpus']==2000000000 and cfg['init'] is True and cfg['restart']=='no','browser live IPC/resources')
    require(cfg['entrypoint']==IDLE[:3] and cfg['command']==[IDLE[3]] and not cfg['pid_mode'] and cfg['network_mode']==marker+'_lab' and not cfg['extra_hosts'] and not cfg['dns_search'] and not cfg['dns_options'],'browser live startup or namespace override')
    actual=set();tmp=[]
    for m in mounts:
        if m['Type']=='tmpfs':tmp.append(m['Destination']);continue
        require(m['Type']=='bind' and type(m['RW']) is bool,'browser live mount kind')
        actual.add(('bind',m['Source'],m['Destination'],not m['RW']))
    require(len(mounts)-len(tmp)==2 and actual==expected_mounts(runtime) and all(p=='/tmp' for p in tmp),'browser live mount identity')
    require(set(cfg['tmpfs'])=={'/tmp'},'browser live tmpfs')
    opts=set(cfg['tmpfs']['/tmp'].split(','))
    require(opts-{'rw'} in ({'nosuid','nodev','size=768m','mode=1777'},{'nosuid','nodev','size=805306368','mode=1777'}),'browser live tmpfs options')
    security=cfg['security']
    require(isinstance(security,list) and len(security)==2 and any(x in ('no-new-privileges','no-new-privileges:true','no-new-privileges=true') for x in security),'browser live security count')
    profiles=[x.split('=',1)[1] if x.startswith('seccomp=') else x.split(':',1)[1] for x in security if x.startswith(('seccomp=','seccomp:'))]
    require(len(profiles)==1 and bc.strict_json(profiles[0])==seccomp,'browser live exact seccomp')
    return {'ip':str(ip),'readonly':True,'private_ipc':True,'no_publish':True,'exact_seccomp':True,'caps_dropped':True,'exact_mounts':True,'tmpfs_bound':True}

def proof(marker,mode,seed,endpoint,worker,net,gateway_sha):
    p={'schema':'a31-browser-worker-v1','marker':marker,'mode':mode,'source_commit':bc.COMMIT,'source_tree':bc.TREE,'image_manifest':bc.IMAGE,'image_config':bc.IMAGE_CONFIG,
       'worker_uid':worker['uid'],'worker_gid':worker['gid'],'origin':'http://'+marker+'.test:3000','expected_ipv4':endpoint['ip'],'expected_port':endpoint['port'],'expected_subnet':net,
       'worker_ipv4':worker['ip'],'worker_iface':worker['iface'],'gateway_binary_sha256':gateway_sha,'seed_rows':1,'seed_id':seed['id'],'project_id':seed['project_id'],'author_id':seed['author_id'],'status_id':seed['status_id']}
    # Caller must independently pass actual topology, mounts, caps, route probe
    # and seed state gates before use; each supplied receipt must be explicit.
    require(set(worker)-{'uid','gid','ip','iface'}==bc.TRUE_KEYS and all(worker[x] is True for x in bc.TRUE_KEYS),'browser outer missing actual proof')
    p.update({k:worker[k] for k in bc.TRUE_KEYS})
    return p

def validate_receipt(result,summary,p,previous_ids):
    expected={'phase','browser_checks_pass','a31_full_pass','requires_external_log_sql_gate','issue_business_mutations','issue_write_http_allowed','mode','proof_sha256','logical_origin','primary','multi_instance','browser_version','css','network_audit','http_receipts','requestfailed','browser_context_and_browser_closed','rc','elapsed_seconds','login_submission'}
    require(isinstance(result,dict) and set(result)==expected,'browser result schema')
    require(result['phase']=='browser_read_complete_external_gates_pending' and result['browser_checks_pass'] is True and result['browser_context_and_browser_closed'] is True and result['a31_full_pass'] is False and result['requires_external_log_sql_gate'] is True and result['issue_business_mutations'] is None and result['issue_write_http_allowed'] is False and result['multi_instance'] is False and type(result['rc']) is int and result['rc']==0,'browser result gate')
    require(result['mode']==p['mode'] and result['logical_origin']==p['origin'] and result['browser_version']==bc.CHROME_VERSION and result['proof_sha256']==summary['proof_sha256'],'browser result identity')
    require(type(result['elapsed_seconds']) in (int,float) and 0<=result['elapsed_seconds']<=240 and result['requestfailed']==[],'browser result time/failure')
    login=result['login_submission'];require(type(login) is dict and set(login)=={'csrf_matches_dom','origin_header','referer_header','host_header'} and login['csrf_matches_dom'] is True and all(login[k] in ('exact','not_observed') for k in ('origin_header','referer_header','host_header')),'browser actual login submission proof')
    rows=result['http_receipts'];require(isinstance(rows,list) and 7<=len(rows)<=bc.MAX_EVENTS,'browser receipt count')
    seen=set(previous_ids);enum=[]
    keys={'method','path','status','rid','peer_verified','peer_ipv4','peer_port','location_same_origin'}
    for r in rows:
        require(type(r) is dict and set(r)==keys and r['peer_verified'] is True and r['peer_ipv4']==p['expected_ipv4'] and r['peer_port']==p['expected_port'],'browser receipt peer')
        require(type(r['status']) is int and r['status'] in (200,204,302,303,304) and bc.request_allowed(p['origin'],r['method'],p['origin']+r['path'],p['seed_id']) and bc.path_only(p['origin']+r['path'])==r['path'],'browser receipt path/status')
        require(r['location_same_origin'] is None or r['location_same_origin'] is True,'browser redirect origin')
        if r['status'] in (302,303):require(r['location_same_origin'] is True,'browser redirect missing location proof')
        static=bc.static_path(r['path']);rid=r['rid']
        require((rid is None and static and p['mode']=='direct') or (isinstance(rid,str) and SAFE_RID.fullmatch(rid) and rid not in seen),'browser RID absent/duplicate')
        if rid is not None:seen.add(rid)
        enum.append({'mode':p['mode'],'request_id':rid,'method':r['method'],'path':r['path'],'status':r['status'],'static_asset':static})
    require(sum(x['method']=='POST' for x in enum)==1,'browser POST count')
    primary=result['primary'];sid=str(p['seed_id'])
    labels={'login_get':('GET','/login',200),'login_post':('POST','/login',302),'account':('GET','/my/account',200),'seed_ui':('GET','/issues/'+sid,200),'reload':('GET','/issues/'+sid,200),'api':('GET','/issues/'+sid+'.json',200)}
    require(set(primary)==set(labels)|{'css'},'browser primary coverage')
    for k,expected_tuple in labels.items():
        r=primary[k];require(r in rows and (r['method'],r['path'],r['status'])==expected_tuple,'browser primary mismatch')
    require(primary['seed_ui']['rid']!=primary['reload']['rid'],'browser reload duplicated request')
    terminal=[i for i,r in enumerate(rows) if r['method']=='GET' and r['path']=='/my/page' and r['status']==200]
    require(len(terminal)==1,'browser redirect terminal missing/ambiguous')
    order=[rows.index(primary['login_get']),rows.index(primary['login_post']),terminal[0],rows.index(primary['account']),rows.index(primary['seed_ui']),rows.index(primary['reload']),rows.index(primary['api'])]
    require(order==sorted(set(order)),'browser primary actual chronological flow')
    css=result['css'];r=primary['css']
    require(set(css)=={'length','sha256','path'} and type(css['length']) is int and 0<css['length']<=5*1024*1024 and re.fullmatch('[a-f0-9]{64}',css['sha256']) and css['path']==r['path'] and r in rows and bc.static_path(r['path']) and re.search(r'/application(?:-[a-f0-9]+)?\.css$',r['path']) and r['method']=='GET' and r['status']==200,'browser CSS mismatch')
    audit=result['network_audit']
    require(set(audit)=={'hops','pending','failed','redirects'} and audit['pending']==0 and audit['failed']==0 and len(audit['hops'])==len(rows),'browser terminal audit')
    hops=audit['hops'];hk={'sequence','network_id_digest','method','path','response_seen','peer_verified','status','terminal'}
    for i,x in enumerate(hops,1):
        require(set(x)==hk and x['sequence']==i and re.fullmatch('[a-f0-9]{64}',x['network_id_digest']) and x['response_seen'] is True and x['peer_verified'] is True and x['terminal'] in ('finished','redirect'),'browser network hop incomplete')
        require((x['terminal']=='redirect')==(x['status'] in (302,303)),'browser network redirect mismatch')
    require(audit['redirects']==sum(x['terminal']=='redirect' for x in hops) and Counter((x['method'],x['path'],x['status']) for x in hops)==Counter((x['method'],x['path'],x['status']) for x in rows),'browser CDP reconciliation')
    chains={}
    for hop in hops:chains.setdefault(hop['network_id_digest'],[]).append(hop)
    for chain in chains.values():
        require([x['terminal'] for x in chain]==['redirect']*(len(chain)-1)+['finished'],'browser CDP digest chain terminal order')
    post=[chain for chain in chains.values() if any(x['method']=='POST' for x in chain)]
    require(len(post)==1 and [(x['method'],x['path'],x['status'],x['terminal']) for x in post[0]]==[('POST','/login',302,'redirect'),('GET','/my/page',200,'finished')],'browser login CDP redirect chain')
    return enum,deepcopy(css),seen

def correlate(rows,app,gateway,authority):
    byid=v10.gateway_log_byid(gateway);out=[]
    for e in rows:
        rid=e['request_id'];result=deepcopy(e)
        if not e['static_asset']:
            starts,ends=v10.app_log_events(app,rid)
            require(starts==[(e['method'],e['path'])] and ends==[e['status']],'browser app RID correlation')
            result['app']=True
        else:
            result['app_controller_log_required']=False
        if e['mode']=='proxy':result['gateway']=v10.safe_gateway_match(byid,e,authority,'complete')
        out.append(result)
    return out

def log_suffix(before,after):
    """Same CID streams separately; rotation or incomplete baseline fails."""
    require(type(before) is str and type(after) is str and (not before or before.endswith('\n')) and after.startswith(before),'browser log baseline changed/rotated')
    suffix=after[len(before):]
    require(not suffix or suffix.endswith('\n'),'browser log suffix incomplete line')
    return suffix

def _app_access(text):
    starts={};ends={}
    for line in text.splitlines():
        # Rails format is e.g. I, [time #pid] INFO -- : [UUID] Started ...
        ms=re.search(r'\bStarted ([A-Z]+) "([^"\r\n]+)"',line)
        me=re.search(r'\bCompleted ([0-9]{3}) ',line)
        if not (ms or me):continue
        require(not (ms and me),'ambiguous app log access')
        match=ms or me
        tags=re.findall(r'\[([A-Za-z0-9._-]{1,128})\]',line[:match.start()])
        require(bool(tags),'app log missing actual RID')
        rid=tags[-1];require(SAFE_RID.fullmatch(rid) is not None,'app log invalid RID')
        if ms:starts.setdefault(rid,[]).append((ms[1],ms[2]))
        else:ends.setdefault(rid,[]).append(int(me[1]))
    return starts,ends

def _gateway_access(text):
    out={}
    for line in text.splitlines():
        if '"request_id"' not in line:continue
        require('{' in line,'gateway access malformed')
        obj=bc.strict_json(line[line.index('{'):])
        require(isinstance(obj,dict) and {'request_id','target','method','status','outcome','upstream','bytes_in','bytes_out'}<=set(obj),'gateway access malformed')
        rid=obj['request_id'];require(isinstance(rid,str) and SAFE_RID.fullmatch(rid) is not None and rid not in out,'gateway access RID duplicate')
        out[rid]=obj
    return out

def correlate_phase(rows,before,after,authority,seed_id):
    """Each app/gateway stdout & stderr independently bounded prefix.
    Independent full new access-set reconciliation, not merely known RID lookup.
    Only proven GET /healthz is allowed background app traffic, including
    possible boundary-crossing health Start/Completed; no hidden login/writes.
    Direct static outside Rails controller logging remains explicit scope limit.
    """
    require(set(before)==set(after)=={'app_stdout','app_stderr','gateway_stdout','gateway_stderr'},'browser log stream schema')
    suffix={k:log_suffix(before[k],after[k]) for k in before}
    app_delta=suffix['app_stdout']+suffix['app_stderr']
    app_base=before['app_stdout']+before['app_stderr']
    gateway_delta=suffix['gateway_stdout']+suffix['gateway_stderr']
    starts,ends=_app_access(app_delta);old_starts,old_ends=_app_access(app_base)
    expected={e['request_id']:e for e in rows if e['request_id'] is not None}
    require(len(expected)==sum(e['request_id'] is not None for e in rows),'browser new log expected RID duplicate')
    gateway=_gateway_access(gateway_delta)
    require(set(gateway)=={e['request_id'] for e in rows if e['mode']=='proxy'},'browser new gateway access set mismatch')
    health={'started':0,'completed':0,'cross_boundary_start':0,'cross_boundary_end':0}
    for rid in set(starts)|set(ends):
        st=starts.get(rid,[]);en=ends.get(rid,[]);ost=old_starts.get(rid,[]);oen=old_ends.get(rid,[])
        if rid in expected:
            e=expected[rid];require(not ost and not oen and len(st)==len(en)==1 and en==[e['status']],'browser app access duplicated/missing')
            method,target=st[0]
            if e['static_asset']:
                require(method==e['method'] and bc.request_allowed('http://'+authority,method,'http://'+authority+target,seed_id) and bc.path_only('http://'+authority+target)==e['path'],'browser static app log mismatch')
            else:require(st==[(e['method'],e['path'])],'browser dynamic app log path/method')
        else:
            require((st==[('GET','/healthz')] and not ost and not oen) or (not st and ost==[('GET','/healthz')] and not oen),'unexpected new app dynamic request')
            require(len(en)<=1 and (not en or 200<=en[0]<300),'background health response mismatch')
            # Only actual strictly identified health RID may cross the boundary.
            health['started']+=len(st);health['completed']+=len(en)
            if not st:require(len(en)==1,'background health orphan');health['cross_boundary_start']+=1
            if st and not en:health['cross_boundary_end']+=1
    for rid,e in expected.items():
        if not e['static_asset']:require(starts.get(rid)==[(e['method'],e['path'])] and ends.get(rid)==[e['status']],'browser dynamic app missing')
        else:require((rid not in starts and rid not in ends) or (len(starts[rid])==len(ends[rid])==1),'browser static app incomplete')
    # Fixed product safeTarget strips query before access log (source 88–91,
    # 272); exact path is required, not accept raw query in gateway logging.
    receipts=correlate(rows,app_delta,gateway_delta,authority)
    return {'receipts':receipts,'new_gateway_count':len(gateway),'new_app_started_count':sum(len(v) for v in starts.values()),'new_app_completed_count':sum(len(v) for v in ends.values()),
            'background_health':health,'prefix_complete':True,'new_access_set_exact':True,'direct_static_outside_rails_logging_not_proven':any(e['mode']=='direct' for e in rows)}
