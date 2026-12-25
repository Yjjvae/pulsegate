"""Additive dedicated dependency tmpfs + startup diagnostics, over frozen Gateway Import V3."""
import argparse, ast, hashlib, inspect, json, os, re, sys, textwrap
from copy import deepcopy
from pathlib import Path
import gateway_import_seam as gateway
import gateway_import_preflight as generated_preflight
import ecs_offline_runner as base
import browser_startup_diag as diag

HERE=Path(__file__).resolve().parent
GATEWAY_SHA='38fdbd50215368baf1bace6d4d327712c62ed532f11b753757d25f44407f9d07'
GATEWAY_LOCK='9dfbe36df890a0eb3f5ba6d0ae7b56e51ee18417868a15263e0f0ff6cd151627'
PREVIOUS_SHA='30c1c1858546469877e86606aabdfa663c272b851bf4b94aed7f11604ac60ef3'
BASE_LOCK='1c1dceea39f112e20b6f26b24603104e7fc0f1de6eb24a89ba7f9ff4be755005'
TMP_ORIGINAL='/tmp:rw,nosuid,nodev,size=768m,mode=1777'
TMP_LOCKED='/tmp:rw,noexec,nosuid,nodev,size=768m,mode=1777'
DEPS_LOCKED='/a31-pydeps:rw,exec,nosuid,nodev,size=384m,mode=0700,uid=1001,gid=1001'
REPAIR_FILES={'browser_dep_seam.py','browser_startup_diag.py','test_browser_dep_repair.py','REPAIR-PLAN.md','DERIVED-WORKER-SHA256.json'}
sha=lambda x:hashlib.sha256(x).hexdigest()
require=base.require
ORIG_MODEL=base.own_model
ORIG_RUNNING=base.browser_running
ORIG_MAKE=gateway.make_runner

def once(s,a,b):
    require(s.count(a)==1,'exact browser dependency source anchor');return s.replace(a,b,1)

def derive_workers(origin):
    previous=base.worker_inputs(origin);out=deepcopy(previous)
    source_lock=base.bc.strict_json((origin.parent/'SOURCE-LOCK.json').read_bytes())['worker_adapter_generated_sha256']
    require({n:sha(b) for n,b in previous.items()}==source_lock,'frozen original generated worker lock')
    s=out['worker-entry.sh'].decode()
    s=once(s,'set -eu\numask 077','''set -eu
umask 077
phase=shell_arguments
trap 'rc=$?; if [ "$rc" -ne 0 ]; then printf "{\\"rc\\":%s,\\"phase\\":\\"%s\\",\\"gate\\":\\"worker_shell_failed\\"}\\n" "$rc" "$phase"; fi' 0''')
    s=once(s,'[ "$(id -u)" -ne 0 ] || exit 65','phase=shell_identity\n[ "$(id -u)" = 1001 ] && [ "$(id -g)" = 1001 ] || exit 65')
    s=once(s,'mkdir -m 700 "$HOME" "/tmp/a31-pydeps-$mode" "/tmp/a31-results-$mode"','''phase=shell_home
mkdir -m 700 "$HOME" "/tmp/a31-results-$mode"
phase=shell_mount_probe
python3 -B /inputs/browser_startup_diag.py --mount-check "$mode" </dev/null
phase=shell_dependency_directory
mkdir -m 700 "/a31-pydeps/$mode"''')
    s=once(s,'cd /wheelhouse','cd /wheelhouse\nphase=wheel_sha')
    s=once(s,"  printf '%s\\n' '{\"rc\":1,\"phase\":\"wheel_sha\"}'; exit 66;","  exit 66;")
    s=once(s,"python3 -m pip --isolated","phase=offline_dependency_install\npython3 -m pip --isolated")
    s=once(s,'--target "/tmp/a31-pydeps-$mode"','--target "/a31-pydeps/$mode"')
    s=once(s,"  printf '%s\\n' '{\"rc\":1,\"phase\":\"offline_dependency_install\"}'; exit 67;","  exit 67;")
    s=once(s,'export PYTHONPATH="/tmp/a31-pydeps-$mode"','export PYTHONPATH="/a31-pydeps/$mode"\nphase=python_entry')
    # stdout is still exclusively the original safe result summary on success.
    # Python controlled failures report in result; early exec failure uses trap.
    out['worker-entry.sh']=s.encode()

    s=out['browser_contract.py'].decode()
    s=once(s,'def runtime_preflight(p):','def runtime_preflight(p, startup=None):\n    if startup is not None: startup.advance("runtime_isolation")')
    s=once(s,'    require(sys.version_info[:2] == (3, 12), "python_abi")','    if startup is not None: startup.advance("python_abi")\n    require(sys.version_info[:2] == (3, 12), "python_abi")\n    if startup is not None: startup.advance("dependency_metadata")')
    out['browser_contract.py']=s.encode()

    s=out['browser_read_probe.py'].decode()
    s=once(s,'from network_guard import NetworkAudit','from network_guard import NetworkAudit\nfrom browser_startup_diag import Diagnostic')
    s=once(s,'''def run_browser(p, s, result):
    import playwright
    from playwright.sync_api import sync_playwright''','''def run_browser(p, s, result, startup):
    startup.advance("typing_extensions_import")
    startup.module("typing_extensions","typing_extensions_target")
    startup.advance("pyee_import")
    startup.module("pyee","pyee_target")
    startup.advance("greenlet_native")
    startup.greenlet_native()
    startup.advance("greenlet_import")
    startup.module("greenlet","greenlet_target")
    # Prove the native extension actually loaded from the wheel target.
    native=sys.modules.get("greenlet._greenlet")
    startup.flags({"greenlet_target":native is not None and Path("/a31-pydeps/"+p["mode"]) in Path(native.__file__).resolve().parents})
    startup.advance("playwright_import")
    playwright=startup.module("playwright","playwright_target")
    startup.advance("playwright_sync_api_import")
    startup.module("playwright.sync_api","playwright_sync_api_target")
    from playwright.sync_api import sync_playwright
    startup.advance("node_driver")
    startup.node(playwright)
    startup.advance("bundle_manifest")''')
    s=once(s,'    require(sha(meta.read_bytes()) == BROWSERS_JSON_SHA, "browser_bundle_manifest")','    require(sha(meta.read_bytes()) == BROWSERS_JSON_SHA, "browser_bundle_manifest")\n    startup.flags({"bundle_manifest_ok":True})')
    s=once(s,'    with sync_playwright() as pw:\n        browser = pw.chromium.launch','    startup.advance("driver_sync_context")\n    with sync_playwright() as pw:\n        startup.advance("chromium_launch")\n        startup.flags({"chromium_sandbox_requested":True})\n        browser = pw.chromium.launch')
    s=once(s,'            require(browser.version == CHROME_VERSION, "actual_browser_version")\n            result["browser_version"] = browser.version\n            ctx = browser.new_context','            startup.advance("chromium_version")\n            require(browser.version == CHROME_VERSION, "actual_browser_version")\n            startup.flags({"browser_version_exact":True})\n            result["browser_version"] = browser.version\n            startup.advance("context_setup")\n            ctx = browser.new_context')
    s=once(s,'                cdp = ctx.new_cdp_session(page)','                startup.advance("cdp_setup")\n                cdp = ctx.new_cdp_session(page)')
    for a,b in (('result["phase"] = "login"','login'),('result["phase"] = "account_and_seed"','account_and_seed'),('result["phase"] = "css"','css'),('result["phase"] = "browser_api_basic_auth"','browser_api_basic_auth'),('result["phase"]="network_audit"','network_audit'),('result["phase"]="closing_browser"','closing_browser')):
        s=once(s,a,'startup.advance("'+b+'")\n'+('                ')+a)
    # The original result allowlist/success summary remain byte-identical.
    s=once(s,'    start=time.monotonic()\n    try:\n','    start=time.monotonic()\n    startup=None\n    try:\n        mode=a.result.parent.name.removeprefix("a31-results-")\n        startup=Diagnostic(mode)\n        startup.advance("worker_admission")\n')
    s=once(s,'            runtime_preflight(p)\n            run_browser(p,s,result)','            runtime_preflight(p,startup)\n            startup.package_metadata()\n            run_browser(p,s,result,startup)')
    s=once(s,'    except GateError as e:\n        result.update(rc=1,browser_checks_pass=False,gate=str(e))','    except GateError as e:\n        if startup is not None:\n            try:startup.fail(e)\n            except Exception:pass\n        result.update(rc=1,browser_checks_pass=False,gate=str(e))')
    s=once(s,'        result.update(rc=1,browser_checks_pass=False,error_type=type(e).__name__)','        if startup is not None:\n            try:startup.fail(e)\n            except Exception:pass\n        result.update(rc=1,browser_checks_pass=False,error_type=type(e).__name__)')
    s=once(s,'''        write_result(a.result,result)
    except Exception:
        print(json.dumps({"browser_checks_pass":False,"rc":1,"gate":"result_write_failed"}))
        return 1''','''        write_result(a.result,result)
        if startup is not None:
            startup.result_written(True)
            if result["rc"]==0:startup.complete()
    except Exception as e:
        if startup is not None:
            try:startup.result_written(False);startup.fail(e)
            except Exception:pass
        print(json.dumps({"browser_checks_pass":False,"rc":1,"phase":"result_write","gate":"result_write_failed"}))
        return 1''')
    out['browser_read_probe.py']=s.encode()
    out['browser_startup_diag.py']=(HERE/'browser_startup_diag.py').read_bytes()
    for n,b in out.items():
        if n.endswith('.py'):ast.parse(b,feature_version=(3,10))
    return previous,out

def expected_mount_model(m):
    require(m['services']['browser']['tmpfs']==[TMP_LOCKED,DEPS_LOCKED],'exact rendered dependency tmpfs policy')
def checked_own_model(m,marker,gateway_ref,runtime):
    expected_mount_model(m)
    original=deepcopy(m);original['services']['browser']['tmpfs']=[TMP_ORIGINAL]
    return ORIG_MODEL(original,marker,gateway_ref,runtime)
def exact_opts(value,size,mode,extra):
    if type(value) is not str:return False
    options=value.split(',')
    if len(options)!=len(set(options)):return False
    fixed={'rw','nosuid','nodev',*extra}
    # Kernel/engine may express exact byte cap and equivalent octal mode.
    opts=set(options)
    size_opts={f'size={size}m',f'size={size*1024**2}'}
    mode_opts={'mode='+mode,'mode='+mode.lstrip('0')}
    return (len(opts&size_opts)==1 and len(opts&mode_opts)==1 and opts-(size_opts|mode_opts)==fixed)
def live_policy(fields):
    require(type(fields.get('host')) is dict and type(fields['host'].get('tmpfs')) is dict,'actual browser tmpfs mapping')
    mounts=fields['host']['tmpfs']
    require(set(mounts)=={'/tmp','/a31-pydeps'} and exact_opts(mounts['/tmp'],768,'1777',{'noexec'}) and exact_opts(mounts['/a31-pydeps'],384,'0700',{'exec','uid=1001','gid=1001'}),'actual browser exact dependency tmpfs options')
    require(type(fields.get('mounts')) is list,'actual browser mount list')
    seen=[m.get('Destination') for m in fields['mounts'] if m.get('Type')=='tmpfs']
    require(set(seen)<={'/tmp','/a31-pydeps'} and len(seen)==len(set(seen)),'actual browser foreign tmpfs')
    # Inspect may omit tmpfs from Mounts; launch admission also requires the
    # actual in-container statvfs/owner/dev/free-space proof, not this field alone.
    projected=deepcopy(fields)
    projected['host']['tmpfs']={'/tmp':','.join(v for v in mounts['/tmp'].split(',') if v!='noexec')}
    projected['mounts']=[m for m in projected['mounts'] if not (m.get('Type')=='tmpfs' and m.get('Destination')=='/a31-pydeps')]
    return projected
def checked_browser_running(runtime,marker,nid,subnet,fields,seccomp):
    x=ORIG_RUNNING(runtime,marker,nid,subnet,live_policy(fields),seccomp)
    return dict(x,dependency_exec_tmpfs_configured=True,ordinary_tmp_noexec_configured=True)

def known_gate_codes(workers):
    names=set()
    for n in ('browser_read_probe.py','browser_contract.py','network_guard.py'):
        t=ast.parse(workers[n])
        for node in ast.walk(t):
            if isinstance(node,ast.Call) and isinstance(node.func,ast.Name):
                if node.func.id=='require' and len(node.args)>=2 and isinstance(node.args[1],ast.Constant) and type(node.args[1].value) is str:names.add(node.args[1].value)
                elif node.func.id=='GateError' and node.args and isinstance(node.args[0],ast.Constant) and type(node.args[0].value) is str:names.add(node.args[0].value)
    return names|{'status_'+x for x in ('login_get','login_post','account','seed_ui','reload','css','api')}|{'result_write_failed','worker_shell_failed'}
def failure_envelope(stdout,rc,gate_codes):
    try:
        require(type(stdout) is str and len(stdout)<=4096,'bounded worker failure summary')
        x=base.bc.strict_json(stdout)
        require(type(x) is dict and type(x.get('rc')) is int and x['rc']!=0,'worker failure summary result')
        if set(x)=={'rc','phase','gate'}:
            require(x['rc']==rc and x['phase'] in diag.SHELL_PHASES and x['gate']=='worker_shell_failed','shell failure envelope')
            return {'classification':'controlled_shell_failure','phase':x['phase'],'gate':'worker_shell_failed'}
        if set(x)=={'browser_checks_pass','rc','phase','gate'}:
            require(x['browser_checks_pass'] is False and x['phase']=='result_write' and x['gate']=='result_write_failed','result-write error envelope')
            return {'classification':'controlled_result_write_failure','phase':'result_write','gate':'result_write_failed'}
        if set(x)=={'browser_checks_pass','phase','rc','bytes','result_sha256'}:
            require(x['browser_checks_pass'] is False and x['phase'] in {'admission','runtime_preflight','login','account_and_seed','css','browser_api_basic_auth','network_audit','closing_browser'} and type(x['bytes']) is int and 0<x['bytes']<=262144 and re.fullmatch('[a-f0-9]{64}',x['result_sha256']),'python failure summary')
            return {'classification':'controlled_worker_failure','phase':x['phase'],'result_sha256':x['result_sha256'],'bytes':x['bytes']}
    except Exception:pass
    return {'classification':'unclassified_worker_failure'}

def derive_phase_method(raw):
    require(sha(raw)==PREVIOUS_SHA,'exact original browser phase source')
    tree=ast.parse(raw);cls=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='BrowserRun')
    fn=next(n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name=='browser_phase')
    s=textwrap.dedent(''.join(raw.decode().splitlines(keepends=True)[fn.lineno-1:fn.end_lineno]))
    start=s.index('    if proc.returncode!=0:\n')
    stop=s.index('    summary=bc.strict_json(proc.stdout)\n',start)
    s=s[:start]+'''    self.collect_startup_diagnostic(mode,cid,proc)
    if proc.returncode!=0:
        require(False,'browser worker exit nonzero')
'''+s[stop:]
    ns=dict(vars(base));exec(compile(s,'<frozen-browser-phase-with-diagnostic-collection>','exec'),ns)
    return ns['browser_phase']

def validate_repair(expected):
    p=HERE/'BROWSER-DEPS-REPAIR-SHA256SUMS'
    require(p.is_file() and not p.is_symlink() and sha(p.read_bytes())==expected,'approved dependency repair manifest')
    seen=set()
    for line in p.read_text().splitlines():
        h,n=line.split('  ',1);require(n in REPAIR_FILES and n not in seen and re.fullmatch('[a-f0-9]{64}',h),'repair member')
        f=HERE/n;require(f.is_file() and not f.is_symlink() and sha(f.read_bytes())==h,'repair member hash');seen.add(n)
    require(seen==REPAIR_FILES,'repair member set')
    require(gateway.HERE==HERE and base.HERE==HERE and sha(Path(gateway.__file__).read_bytes())==GATEWAY_SHA and sha(Path(generated_preflight.__file__).read_bytes())=='fc568003a72ed3351c30a15ac417fccc92951b366cc8e3677a1aa50087a3b8cb','frozen import V3 co-location')
    gateway.verify_seam(GATEWAY_LOCK)
    base.verify_handoff(BASE_LOCK)
    previous,out=derive_workers(base.HERE/'browser_origin')
    expected=base.bc.strict_json((HERE/'DERIVED-WORKER-SHA256.json').read_bytes())
    require(expected=={n:sha(b) for n,b in out.items()},'derived dependency worker hashes')
    return previous,out

def make_repair_runner(opt,previous,out):
    cls=ORIG_MAKE(opt)
    method=derive_phase_method(Path(base.__file__).read_bytes())
    allowed=known_gate_codes(out)
    class RepairRun(cls):
        browser_phase=method
        def __init__(self,args,manifest,outer_start,seccomp):
            super().__init__(args,manifest,outer_start,seccomp)
            try:
                require(self.model['services']['browser']['tmpfs']==[TMP_ORIGINAL],'original tmpfs policy')
                require({p.name:sha(p.read_bytes()) for p in self.inputs.iterdir()}=={n:sha(b) for n,b in previous.items()},'exact previously staged browser input bytes')
                for n,b in out.items():
                    dest=self.inputs/n
                    if n in previous and previous[n]==b:continue
                    tmp=self.inputs/(n+'.repair-new')
                    require(not tmp.exists() and not tmp.is_symlink(),'repair destination collision')
                    with tmp.open('xb') as f:f.write(b)
                    tmp.chmod(0o444);tmp.replace(dest)
                require({p.name:sha(p.read_bytes()) for p in self.inputs.iterdir()}=={n:sha(b) for n,b in out.items()},'actual derived browser input bytes')
                self.model['services']['browser']['tmpfs']=[TMP_LOCKED,DEPS_LOCKED]
                base.put(self.runtime/'compose.json',self.model)
                orig_input=base.bc.strict_json((self.result/'browser-input-lock.json').read_bytes())
                require(orig_input['worker_inputs']=={n:sha(b) for n,b in previous.items()},'original input receipt identity')
                orig_input['original_worker_inputs']=orig_input['worker_inputs'];orig_input['worker_inputs']={n:sha(b) for n,b in out.items()}
                orig_input['dedicated_dependency_tmpfs_repair']=True
                base.put(self.result/'browser-input-lock.json',orig_input)
                base.put(self.result/'browser-dependency-repair-input.json',{'prior_inputs_sha256':{n:sha(b) for n,b in previous.items()},'effective_inputs_sha256':{n:sha(b) for n,b in out.items()},'effective_tmpfs':self.model['services']['browser']['tmpfs'],'actual_mount_flags_pending':True,'actual_browser_read_pass':False})
            except Exception:
                ds=base.constructor_cleanup(self.expected_envelope,self.envelope_identity,self.runtime,self.marker)
                if base.same_envelope(self.expected_envelope,self.envelope_identity):base.put(self.expected_envelope/'constructor-outcome.json',ds)
                raise
        def configuration(self):
            expected_mount_model(self.model)
            return super().configuration()
        def collect_startup_diagnostic(self,mode,cid,proc):
            # One read of exact fixed startup proof, after the completed worker.
            require(self.dc(['info','--format','{{.ID}}'],'browser-startup-diagnostic-daemon').stdout.strip()==self.daemon_id and self.ownership()==self.initial_owned_names and self.service_cid('browser','browser-startup-diagnostic-CID')==cid,'startup diagnostic owner/daemon/CID changed')
            self.bind_image('browser',cid,'browser-startup-diagnostic')
            raw=self.dc(['exec','--user','pwuser',cid,'cat','/tmp/a31-results-'+mode+'/startup-diagnostic.json'],'browser-'+mode+'-startup-diagnostic',timeout=10,ok=False)
            d=None
            try:
                require(raw.returncode==0 and 0<len(raw.stdout)<=8192,'actual startup diagnostic bytes')
                d=diag.valid_doc(base.bc.strict_json(raw.stdout),mode)
                base.put(self.result/('browser-startup-'+mode+'.json'),d)
            except Exception:
                d=None
            if proc.returncode!=0:
                x=failure_envelope(proc.stdout,proc.returncode,allowed)
                # If an exact completed failure result was emitted, retain only
                # fixed gate/class, never raw result (may have app data).
                if 'result_sha256' in x:
                    try:
                        q=self.dc(['exec','--user','pwuser',cid,'cat','/tmp/a31-results-'+mode+'/browser-'+mode+'.json'],'browser-'+mode+'-failure-receipt',timeout=10,ok=False)
                        b=q.stdout.encode();require(q.returncode==0 and len(b)==x['bytes'] and sha(b)==x['result_sha256'],'failure receipt identity')
                        e=base.bc.strict_json(q.stdout);require(type(e) is dict and e.get('browser_checks_pass') is False,'worker failure result')
                        if e.get('gate') in allowed:x['gate']=e['gate']
                        if e.get('error_type') in diag.EXCEPTIONS:x['error_type']=e['error_type']
                    except Exception:pass
                x.update(worker_rc=proc.returncode,raw_streams_retained=False,startup_diagnostic_verified=d is not None)
                if d is not None:x.update(startup_phase=d['phase'],startup_exception_class=d['exception_class'],startup_category=d['category'])
                base.put(self.result/('browser-failure-'+mode+'.json'),x)
            else:
                require(d is not None and d['passed'] is True,'complete actual startup dependency proof')
    return RepairRun

def main(argv=None):
    p=argparse.ArgumentParser(add_help=False,allow_abbrev=False);p.add_argument('--browser-deps-exec-repair',action='store_true',required=True);p.add_argument('--expected-browser-deps-repair-sha',required=True)
    opt,rest=p.parse_known_args(argv)
    require(rest.count('--verified-gateway-import')==1 and rest.count('--execute')==1 and rest.count('--authorized-window')==1,'explicit import and browser dependency repair gate')
    previous,out=validate_repair(opt.expected_browser_deps_repair_sha)
    # The original base functions remain frozen. Narrow projections validate
    # the added tmpfs before invoking original validators. No live substitutions.
    previous_refs=(base.own_model,base.browser_running,generated_preflight.browser_running,gateway.make_runner)
    try:
        base.own_model=checked_own_model;base.browser_running=checked_browser_running;generated_preflight.browser_running=checked_browser_running
        gateway.make_runner=lambda opt:make_repair_runner(opt,previous,out)
        return gateway.main(rest)
    finally:
        base.own_model,base.browser_running,generated_preflight.browser_running,gateway.make_runner=previous_refs
if __name__=='__main__':sys.exit(main())

