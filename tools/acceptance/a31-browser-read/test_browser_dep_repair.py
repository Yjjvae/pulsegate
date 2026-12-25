"""Pure trial of narrow repair, opt-in config-only never uses a real daemon."""
import copy,json,os,stat,subprocess,sys,tempfile,types,unittest
from pathlib import Path
from unittest.mock import patch
import browser_dep_seam as s
import browser_startup_diag as d
import ecs_offline_runner as r
from test_ecs_offline import alias
from test_integration import M

G='a31-offline.invalid/gateway:9790bbbc797f5cb7'
def mount_fixture():
    t=types.SimpleNamespace(f_flag=os.ST_NOEXEC|os.ST_NOSUID|os.ST_NODEV,f_frsize=4096,f_blocks=d.TMP_BYTES//4096,f_bavail=100000,f_favail=100000)
    p=types.SimpleNamespace(f_flag=os.ST_NOSUID|os.ST_NODEV,f_frsize=4096,f_blocks=d.DEPS_BYTES//4096,f_bavail=d.DEPS_BYTES//4096,f_favail=100000)
    ts=types.SimpleNamespace(st_dev=1);ds=types.SimpleNamespace(st_dev=2,st_mode=stat.S_IFDIR|0o700,st_uid=1001,st_gid=1001)
    return t,p,ts,ds
def actual_fields():
    return {'host':{'tmpfs':{'/tmp':s.TMP_LOCKED.split(':',1)[1],'/a31-pydeps':s.DEPS_LOCKED.split(':',1)[1]}},'mounts':[{'Type':'tmpfs','Destination':'/tmp'},{'Type':'tmpfs','Destination':'/a31-pydeps'}]}
def fake_doc():
    return {'schema':'a31-browser-startup-diag-v1','mode':'direct','phase':'complete','stages':list(d.PHASES),'checks':{k:True for k in d.CHECKS},'passed':True,'exception_class':None,'category':None,'result_write_ok':True}

class Tests(unittest.TestCase):
 def test_original_and_derived_exact(self):
    old,new=s.derive_workers(r.HERE/'browser_origin')
    self.assertEqual({n:s.sha(b) for n,b in new.items()},json.loads((s.HERE/'DERIVED-WORKER-SHA256.json').read_bytes()))
    self.assertEqual({n for n in new if old.get(n)!=new[n]},{'worker-entry.sh','browser_contract.py','browser_read_probe.py','browser_startup_diag.py'})
    self.assertEqual(subprocess.run(['/bin/sh','-n'],input=new['worker-entry.sh'],capture_output=True,check=False).returncode,0)
    self.assertIn(b'--target "/a31-pydeps/$mode"',new['worker-entry.sh']);self.assertIn(b'--require-hashes --no-cache-dir',new['worker-entry.sh'])
    self.assertIn(b'chromium_sandbox=True',new['browser_read_probe.py']);self.assertNotIn(b'--no-sandbox',new['browser_read_probe.py'])
    self.assertIn(b'Fetch.continueRequest',new['browser_read_probe.py'])
    self.assertIn(b'network.verify(receipts)',new['browser_read_probe.py'])
 def test_original_phase_derivation(self):
    s.derive_phase_method(Path(r.__file__).read_bytes())
    with self.assertRaises(Exception):s.derive_phase_method(Path(r.__file__).read_bytes()+b'\n')
 def test_mount_flags_positive(self):
    self.assertEqual(set(d.mount_projection(*mount_fixture())),d.MOUNT_CHECKS)
    self.assertTrue(all(d.mount_projection(*mount_fixture()).values()))
 def test_mount_flags_negative(self):
    for i,k,v,bad in [(0,'f_flag',os.ST_NOSUID|os.ST_NODEV,'tmp_noexec'),(1,'f_flag',os.ST_NOEXEC|os.ST_NOSUID|os.ST_NODEV,'deps_exec'),(1,'f_flag',os.ST_NODEV,'deps_nosuid'),(1,'f_flag',os.ST_NOSUID,'deps_nodev'),(1,'f_blocks',1,'deps_size_exact'),(3,'st_uid',1000,'deps_owner_mode'),(3,'st_gid',1000,'deps_owner_mode'),(3,'st_mode',stat.S_IFDIR|0o777,'deps_owner_mode'),(3,'st_dev',1,'distinct_mount_devices'),(1,'f_bavail',0,'deps_free_bytes'),(1,'f_favail',0,'deps_free_inodes')]:
        f=mount_fixture();setattr(f[i],k,v);self.assertFalse(d.mount_projection(*f)[bad])
 def test_live_exact_projection(self):
    f=actual_fields();orig=copy.deepcopy(f);x=s.live_policy(f)
    self.assertEqual(f,orig);self.assertEqual(x['host']['tmpfs'],{'/tmp':s.TMP_ORIGINAL.split(':',1)[1]})
    self.assertEqual(x['mounts'],[{'Type':'tmpfs','Destination':'/tmp'}])
    f['host']['tmpfs']['/a31-pydeps']=f['host']['tmpfs']['/a31-pydeps'].replace('384m',str(d.DEPS_BYTES)).replace('0700','700')
    s.live_policy(f)
 def test_live_negative(self):
    mutations=[('/tmp','noexec','exec'),('/a31-pydeps','exec','noexec'),('/a31-pydeps','nosuid','suid'),('/a31-pydeps','nodev','dev'),('/a31-pydeps','uid=1001','uid=0'),('/a31-pydeps','gid=1001','gid=0'),('/a31-pydeps','384m','768m'),('/a31-pydeps','0700','1777'),('/a31-pydeps','exec','exec,exec'),('/a31-pydeps','exec','exec,unknown')]
    for key,a,b in mutations:
        f=actual_fields();f['host']['tmpfs'][key]=f['host']['tmpfs'][key].replace(a,b,1)
        with self.assertRaises(Exception):s.live_policy(f)
    f=actual_fields();f['mounts'].append({'Type':'tmpfs','Destination':'/foreign'})
    with self.assertRaises(Exception):s.live_policy(f)
 def test_model_exact(self):
    m={'services':{'browser':{'tmpfs':[s.TMP_LOCKED,s.DEPS_LOCKED]}}};s.expected_mount_model(m)
    for k in ([s.TMP_ORIGINAL,s.DEPS_LOCKED],[s.TMP_LOCKED],[s.TMP_LOCKED,s.DEPS_LOCKED,s.DEPS_LOCKED]):
        with self.assertRaises(Exception):s.expected_mount_model({'services':{'browser':{'tmpfs':k}}})
 def test_closed_error_categories(self):
    for error,cat in [(ImportError('secret URL failed to map segment from shared object'),'native_map_denied'),(ModuleNotFoundError('fake credential'),'missing_module'),(ImportError('GLIBC_2.99 not found'),'native_abi_mismatch'),(ImportError('undefined symbol log text'),'native_undefined_symbol'),(PermissionError('path secret'),'permission_denied'),(RuntimeError('No usable sandbox! private'),'chromium_no_usable_sandbox'),(RuntimeError('Failed to move to new namespace: Operation not permitted'),'chromium_namespace_denied'),(RuntimeError("Executable doesn't exist private"),'chromium_missing_binary'),(TimeoutError('secret'),'timeout')]:
        cls,c=d.classify(error);self.assertEqual(c,cat);self.assertIn(cls,d.EXCEPTIONS)
        self.assertNotIn('secret',json.dumps([cls,c]))
 def test_complete_receipt_fail_closed(self):
    f=fake_doc();self.assertEqual(d.valid_doc(f,'direct'),f)
    for key,val in [('phase','unknown'),('result_write_ok',False),('exception_class','arbitrary'),('mode','proxy')]:
        m=copy.deepcopy(f);m[key]=val
        with self.assertRaises(Exception):d.valid_doc(m,'direct')
    m=copy.deepcopy(f);m['checks']['node_version_ok']=False
    with self.assertRaises(Exception):d.valid_doc(m,'direct')
    m=copy.deepcopy(f);m['checks'].pop('deps_exec')
    with self.assertRaises(Exception):d.valid_doc(m,'direct')
    m=copy.deepcopy(f);m['stages'].remove('greenlet_import')
    with self.assertRaises(Exception):d.valid_doc(m,'direct')
 def test_shell_fixed_envelope(self):
    valid={'rc':67,'phase':'offline_dependency_install','gate':'worker_shell_failed'}
    self.assertEqual(s.failure_envelope(json.dumps(valid),67,set())['classification'],'controlled_shell_failure')
    valid['phase']='anything_else';self.assertEqual(s.failure_envelope(json.dumps(valid),67,set())['classification'],'unclassified_worker_failure')
    bad={'rc':1,'phase':'result_write','gate':'result_write_failed','browser_checks_pass':False}
    self.assertEqual(s.failure_envelope(json.dumps(bad),1,set())['classification'],'controlled_result_write_failure')
 def test_node_failure_never_retains_raw(self):
    mock=types.SimpleNamespace(__file__='/a31-pydeps/direct/playwright/__init__.py')
    dmock=types.SimpleNamespace(mode='direct',flags=lambda v: self.assertTrue(all(v.values())))
    with patch.object(d,'driver_paths_exact',return_value=True),patch.object(d.importlib,'import_module',return_value=object()),patch.object(d,'elf_amd64',return_value=True),patch.object(Path,'is_file',return_value=True),patch.object(os,'access',return_value=True),patch.object(os,'statvfs',return_value=types.SimpleNamespace(f_flag=0)),patch.object(subprocess,'run',return_value=types.SimpleNamespace(returncode=1,stdout=b'v23.0.0',stderr=b'PRIVATE')):
        with self.assertRaises(AssertionError):d.Diagnostic.node(dmock,mock)
 def test_exact_driver_api_path_no_override(self):
    root=Path('/a31-pydeps/direct/playwright')
    x=types.SimpleNamespace(__file__=str(root/'_impl/_driver.py'),compute_driver_executable=lambda:(str(root/'driver/node'),str(root/'driver/package/cli.js')))
    with patch.dict(os.environ,{},clear=True),patch.object(Path,'resolve',lambda p,strict=False:p),patch.object(Path,'is_file',return_value=True),patch.object(Path,'is_symlink',return_value=False),patch.object(os,'access',return_value=True):
        self.assertTrue(d.driver_paths_exact(root,x))
        for bad in (('/usr/bin/node',str(root/'driver/package/cli.js')),(str(root/'driver/node'),'/other/cli.js'),('node','cli.js')):
            y=types.SimpleNamespace(__file__=x.__file__,compute_driver_executable=lambda:bad)
            self.assertFalse(d.driver_paths_exact(root,y))
        with patch.dict(os.environ,{'PLAYWRIGHT_NODEJS_PATH':'/untrusted/node'}):self.assertFalse(d.driver_paths_exact(root,x))
        with patch.dict(os.environ,{'PLAYWRIGHT_NODEJS_PATH':''}):self.assertFalse(d.driver_paths_exact(root,x))
 def test_actual_fixed_shell_invalid_argument(self):
    _,out=s.derive_workers(r.HERE/'browser_origin')
    q=subprocess.run(['/bin/sh','-s','--','invalid-mode'],input=out['worker-entry.sh'],capture_output=True,check=False)
    self.assertEqual(q.returncode,64)
    self.assertEqual(s.failure_envelope(q.stdout.decode(),q.returncode,set())['classification'],'controlled_shell_failure')

def synthetic_config_smoke():
    # Identical approved config-only procedure; all paths and credentials synthetic.
    os.umask(0o077);docker=r.binary_identity('/usr/bin/docker')
    with tempfile.TemporaryDirectory(prefix='a31-deps-compose-only-') as td:
        folder=Path(td).resolve();runtime=folder/'runtime'
        with patch.object(r.v10.secrets,'token_hex',side_effect=lambda n:'a'*(n*2)),patch.object(r.v10.secrets,'token_urlsafe',side_effect=lambda n:'synthetic-fixture-only-'+'x'*n):
            _,model,_=r.v10.create_runtime(runtime,M,G)
        for n in ('browser-inputs','browser-wheelhouse'):
            path=runtime/n;path.mkdir(mode=0o755);path.chmod(0o755)
        (runtime/r.SECCOMP).write_text('{"defaultAction":"SCMP_ACT_ERRNO"}')
        model['services']['browser']=r.service(runtime)
        refs={'app':alias('redmine'),'db':alias('postgres'),'client':alias('python'),'browser':r.IMAGE}
        for n,ref in refs.items():model['services'][n]['image']=ref;model['services'][n]['platform']='linux/amd64'
        model['services']['gateway']['platform']='linux/amd64'
        model['services']['browser']['tmpfs']=[s.TMP_LOCKED,s.DEPS_LOCKED]
        r.v10.put(runtime/'compose.json',model);source=(runtime/'compose.json').read_bytes()
        sock=folder/'nonexistent-docker.sock';r.require(not sock.exists(),'synthetic socket absent')
        env={'PATH':'/usr/bin:/bin:/usr/sbin:/sbin','HOME':str(runtime),'DOCKER_CONFIG':str(runtime/'docker-config'),'DOCKER_HOST':'unix://'+str(sock),'LANG':'C.UTF-8'}
        ver=subprocess.run([docker,'compose','version'],env=env,cwd=runtime,text=True,capture_output=True,timeout=10)
        r.require(ver.returncode==0 and ver.stdout.strip().startswith('Docker Compose version 2.40.3'),'synthetic Compose version mismatch')
        cmd=[docker,'compose','--project-directory',str(runtime),'--project-name',M,'-f',str(runtime/'compose.json')]
        calls=[]
        def cc(args,gate):
            r.require(args==['config','--format','json'] and gate=='compose-config' and not calls,'unexpected synthetic invocation');calls.append(gate)
            result=subprocess.run(cmd+args,env=env,cwd=runtime,capture_output=True,text=True,timeout=15)
            r.require(result.returncode==0,'synthetic Compose config failed')
            return result
        result=folder/'result';result.mkdir(mode=0o700)
        obj=types.SimpleNamespace(reference_by_service=refs,marker=M,gateway=G,runtime=runtime,result=result,model=model,cc=cc)
        with patch.object(r,'own_model',s.checked_own_model):r.BrowserRun.configuration(obj)
        proj=json.loads((result/'compose-isolation.json').read_text())['known_renderer_projection']
        r.require(len(calls)==1 and (runtime/'compose.json').read_bytes()==source and proj['rendered_omitted_create_host_path_count']==2 and proj['rendered_fixed_idle_dollar_escape'] is True,'full config projection changed')
        print(json.dumps({'synthetic_full_model_gate_pass':True,'compose_version':ver.stdout.strip(),'config_rc':0,'invocations':len(calls),'known_renderer_projection':proj,'new_exact_tmpfs_model_pass':True,'nonexistent_docker_socket_used':True,'original_model_untouched':True,'actual_mount_or_browser_pass':False},sort_keys=True))
if __name__=='__main__':
    if sys.argv[1:]==['--synthetic-config']:synthetic_config_smoke()
    else:unittest.main(verbosity=2)

