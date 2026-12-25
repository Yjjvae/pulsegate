#!/usr/bin/env python3
"""Pure fixtures; no Docker, image load, network, host identity or live browser."""
import ast,copy,hashlib,json,os,subprocess,sys,tarfile,tempfile,types,unittest
from pathlib import Path
from unittest.mock import patch
import ecs_offline_images as o
import ecs_offline_runner as r

CID='a'*64
MEDIA='application/vnd.oci.image.manifest.v1+json'
IDX='application/vnd.oci.image.index.v1+json'
CONFIG='sha256:'+'1'*64
NS=10**9

def canon(x):return json.dumps(x,sort_keys=True,separators=(',',':')).encode()

def locks():return o.source_locks((o.HERE/'offline-source-locks.json').read_bytes())
def proof(lock):
 return dict(verified=True,source=lock['source'],archive_sha256='sha256:'+'a'*64,archive_bytes=1024,members=12,root_digest=lock['root_digest'],root_size=lock['root_size'],manifest_digest=lock['manifest_digest'],manifest_size=lock['manifest_size'],config_digest=CONFIG,config_size=500,platform='linux/amd64',layers=[{'digest':'sha256:'+format(i+5,'064x'),'bytes':10,'diff_id':h,'unpacked_bytes':20} for i,h in enumerate(lock['diff_ids'])],unpacked_bytes=len(lock['diff_ids'])*20,untagged=True)

def alias(key):return 'a31-offline.invalid/pulsegate:aaaaaaaaaaaaaaaa-'+key

def item(lock,ref,selected):
 root=lock['root_digest'];child=lock['manifest_digest'];want=child if selected else root;size=lock['manifest_size'] if selected else lock['root_size'];media=MEDIA if selected or root==child else IDX
 return {'Id':want,'Descriptor':{'digest':want,'size':size,'mediaType':media},'RepoTags':[ref],'RepoDigests':[],'Os':'linux','Architecture':'amd64','RootFS':{'Type':'layers','Layers':lock['diff_ids'][:]}}

def receipt_fixture():
 l=locks();proofs={k:proof(v) for k,v in l.items()};images={}
 for k,v in l.items():
  ref=alias(k);p=proofs[k];images[k]={'source_proof_sha256':o.PROOF_SHA[k],'target_proof_sha256':o.PROOF_SHA[k],'archive_sha256':p['archive_sha256'],'archive_bytes':p['archive_bytes'],'archive_digest_checked_before_load':True,'load_rc':0,'load_stream_no_unpack_error':True,'ref':ref,'alias_created':True,'alias_absence_verified':True,'alias_verified_after':True,'actual_root':item(v,ref,False),'actual_selected':item(v,ref,True)}
 rec={'schema':o.IMPORT_SCHEMA,'machine_sha256':'a'*64,'boot_id_sha256':'b'*64,'daemon_id':'demo-daemon','source_lock_sha256':o.SOURCE_LOCK_SHA,'hub_direct_preflight_sha256':o.HUB_PREFLIGHT_SHA,'hub_diagnosis_sha256':o.HUB_DIAGNOSIS_SHA,'hub_direct_status':'TCP_443_TIMEOUT_BEFORE_TLS','images':images}
 return l,proofs,rec

def check_receipt(rec,l,p,expected=None):
 raw=canon(rec);return o.validate_import_receipt(raw,l,p,expected or o.sha(raw),machine='a'*64,boot='b'*64,daemon='demo-daemon')

def bchain():return {'manifest_digest':o.MANIFEST,'manifest_bytes':1166,'media_type':'application/vnd.docker.distribution.manifest.v2+json','config_digest':o.BROWSER_CONFIG,'config_bytes':800,'layer_count':4,'compressed_layer_bytes':996036040}

def browser_item():
 c=bchain();return {'Id':o.MANIFEST,'Descriptor':{'digest':o.MANIFEST,'size':c['manifest_bytes'],'mediaType':c['media_type']},'RepoTags':[],'RepoDigests':[o.BROWSER],'Os':'linux','Architecture':'amd64','RootFS':{'Type':'layers','Layers':o.BROWSER_DIFF_IDS[:]}}

class OfflineTests(unittest.TestCase):
 def test_source_lock_and_proof_chain(self):
  l=locks();self.assertEqual(set(l),o.KEYS)
  for v in l.values():
   p=proof(v);raw=canon(p);self.assertEqual(o.validate_proof(raw,v,o.sha(raw)),p)
   z=copy.deepcopy(p);z['layers'][0]['diff_id']='sha256:'+'f'*64;bad=canon(z)
   with self.assertRaises(o.OfflineGate):o.validate_proof(bad,v,o.sha(bad))
  with self.assertRaises(o.OfflineGate):o.source_locks((o.HERE/'offline-source-locks.json').read_bytes()+b'\n')
 def test_import_receipt_and_alias_no_overwrite(self):
  l,p,rec=receipt_fixture();self.assertEqual(check_receipt(rec,l,p),rec)
  for change in [lambda z:z.update(boot_id_sha256='f'*64),lambda z:z.update(hub_direct_status='PASS'),lambda z:z['images']['python'].update(target_proof_sha256='0'*64),lambda z:z['images']['python'].update(load_rc=1),lambda z:z['images']['python'].update(load_stream_no_unpack_error=False),lambda z:z['images']['python'].update(archive_digest_checked_before_load=False),lambda z:z['images']['python'].update(archive_sha256='sha256:'+'f'*64),lambda z:z['images']['ubuntu'].update(ref='ubuntu:24.04'),lambda z:z['images']['postgres'].update(alias_absence_verified=False),lambda z:z['images']['postgres']['actual_root'].update(RepoTags=z['images']['postgres']['ref']),lambda z:z['images']['redmine']['actual_root']['Descriptor'].update(size=1),lambda z:z['images']['redmine']['actual_selected']['RootFS']['Layers'].reverse()]:
   x=copy.deepcopy(rec);change(x)
   with self.assertRaises(o.OfflineGate):check_receipt(x,l,p)
  with self.assertRaises(o.OfflineGate):check_receipt(rec,l,p,'0'*64)
  raw=canon(rec)
  with self.assertRaises(o.OfflineGate):o.validate_import_receipt(raw,l,p,o.sha(raw),machine='a'*64,boot='f'*64,daemon='demo-daemon')
  self.assertEqual(o.validate_import_receipt(raw,l,p,o.sha(raw),machine='a'*64,boot='f'*64,daemon='demo-daemon',allow_persistent=True),rec)
  with self.assertRaises(o.OfflineGate):o.validate_import_receipt(raw,l,p,o.sha(raw),machine='e'*64,boot='f'*64,daemon='demo-daemon',allow_persistent=True)
 def test_exact_selected_child_and_parent_not_interchangeable(self):
  l=locks()['redmine'];p=proof(l);ref=alias('redmine');root=item(l,ref,False);child=item(l,ref,True)
  self.assertNotEqual(root['Id'],child['Id']);self.assertEqual(o.imported_image('redmine',root,l,p,ref,selected=False)['id'],l['root_digest'])
  self.assertEqual(o.imported_image('redmine',child,l,p,ref,selected=True)['id'],l['manifest_digest'])
  with self.assertRaises(o.OfflineGate):o.imported_image('redmine',root,l,p,ref,selected=True)
  with self.assertRaises(o.OfflineGate):o.imported_image('redmine',child,l,p,ref,selected=False)
  official=copy.deepcopy(root);official.update(RepoTags=[],RepoDigests=[l['source']]);o.imported_image('redmine',official,l,p,l['source'],selected=False)
  with self.assertRaises(o.OfflineGate):o.imported_image('redmine',root,l,p,l['source'],selected=False)
 def test_readonly_inventory_rechecks_actual(self):
  l,p,rec=receipt_fixture();check_receipt(rec,l,p);calls=[]
  def inspect(ref,sel):
   calls.append((ref,sel))
   if ref==o.BROWSER:return browser_item()
   k=next(k for k in l if rec['images'][k]['ref']==ref)
   return item(l[k],ref,sel)
  x=o.observe_imports(inspect,l,p,rec,bchain());self.assertEqual(set(x),o.KEYS|{'browser'});self.assertEqual(len(calls),10)
  def bad(ref,sel):
   v=inspect(ref,sel)
   if ref==alias('ubuntu'):v['RootFS']['Layers'][0]='sha256:'+'c'*64
   return v
  with self.assertRaises(o.OfflineGate):o.observe_imports(bad,l,p,rec,bchain())
 def test_browser_actual_manifest_and_config_chain(self):
  x={'schemaVersion':2,'mediaType':MEDIA,'config':{'mediaType':'application/vnd.oci.image.config.v1+json','digest':CONFIG,'size':24},'layers':[{'digest':'sha256:'+'a'*64,'size':10}]}
  raw=canon(x);d='sha256:'+o.sha(raw);self.assertEqual(o.browser_manifest(raw,d,CONFIG,10,1)['config_digest'],CONFIG)
  with self.assertRaises(o.OfflineGate):o.browser_manifest(raw+b'\n',d,CONFIG,10,1)
  bad=copy.deepcopy(x);bad['config']['digest']='sha256:'+'b'*64;b=canon(bad)
  with self.assertRaises(o.OfflineGate):o.browser_manifest(b,'sha256:'+o.sha(b),CONFIG,10,1)
  got=o.browser_image(browser_item(),bchain());self.assertFalse(got['raw_config_blob_independently_read'])
  for mutate in [lambda v:v.update(Id=o.BROWSER_CONFIG),lambda v:v['Descriptor'].update(size=1165),lambda v:v['RootFS']['Layers'].reverse(),lambda v:v.update(RepoDigests=['foreign@'+o.MANIFEST])]:
   bad=browser_item();mutate(bad)
   with self.assertRaises(o.OfflineGate):o.browser_image(bad,bchain())
 def test_running_exact_manifest_descriptor_owned_cid(self):
  l=locks()['postgres'];d={'digest':l['manifest_digest'],'size':l['manifest_size'],'mediaType':MEDIA,'platform':{'os':'linux','architecture':'amd64'}}
  self.assertTrue(o.runtime_binding(CID,l['root_digest'],d,l['root_digest'],l['manifest_digest'],l['manifest_size'],MEDIA)['descriptor_verified'])
  for cid,img,v in [('wrong',l['root_digest'],d),(CID,l['manifest_digest'],d),(CID,l['root_digest'],{**d,'digest':l['root_digest']}),(CID,l['root_digest'],{**d,'platform':{'os':'linux','architecture':'arm64'}}),(CID,l['root_digest'],{k:v for k,v in d.items() if k!='platform'})]:
   with self.assertRaises(o.OfflineGate):o.runtime_binding(cid,img,v,l['root_digest'],l['manifest_digest'],l['manifest_size'],MEDIA)
 def test_derivation_only_three_from_references(self):
  with tarfile.open(o.HERE/'base_v10/source.tar') as t:raw=t.extractfile('Dockerfile').read()
  new=o.derived_recipe(raw,alias('ubuntu'));a,b=raw.splitlines(),new.splitlines();self.assertEqual(len(a),len(b));changes=[i for i in range(len(a)) if a[i]!=b[i]];self.assertEqual(len(changes),3)
  for i in changes:self.assertEqual(b[i],a[i].replace(b'ubuntu:24.04',alias('ubuntu').encode(),1))
  for bad in ['ubuntu:24.04','other.invalid/root:tag',alias('python')]:
   with self.assertRaises(o.OfflineGate):o.derived_recipe(raw,bad)
  with self.assertRaises(o.OfflineGate):o.derived_recipe(raw+b'\n',alias('ubuntu'))
 def test_actual_compose_alias_projection_retains_original_guards(self):
  from test_integration import make_model,M,G
  with tempfile.TemporaryDirectory() as td:
   root=Path(td);runtime=root/'runtime';model=make_model(runtime);refs={'app':alias('redmine'),'db':alias('postgres'),'client':alias('python'),'browser':o.BROWSER}
   for name in ('browser-inputs','browser-wheelhouse'):
    q=runtime/name;q.mkdir(mode=0o755);q.chmod(0o755)
   for name,ref in refs.items():model['services'][name]['image']=ref;model['services'][name]['platform']='linux/amd64'
   p=runtime/'compose.json';p.write_text(json.dumps(model));source_bytes=p.read_bytes()
   x=types.SimpleNamespace(reference_by_service=refs,marker=M,gateway=G,runtime=runtime,result=root,model=model)
   normalized=copy.deepcopy(model)
   # Actual synthetic Compose 2.40.3 full JSON render shape (not historical ECS raw output).
   for v in normalized['services']['browser']['volumes']:v['bind']={}
   cmd=normalized['services']['browser']['command'][0]
   normalized['services']['browser']['command']=[cmd.replace('$(id -u)','$$(id -u)',1)]
   untouched=copy.deepcopy(normalized);x.cc=lambda args,gate:types.SimpleNamespace(stdout=json.dumps(normalized))
   with self.assertRaises((r.v10.GateError,ValueError,TypeError)):r.own_model(normalized,M,G,runtime) # original gate not relaxed
   r.BrowserRun.configuration(x)
   projection=json.loads((root/'compose-isolation.json').read_text())
   self.assertEqual(projection['services']['app']['image'],refs['app'])
   self.assertEqual(projection['known_renderer_projection']['rendered_omitted_create_host_path_count'],2)
   self.assertTrue(projection['known_renderer_projection']['rendered_fixed_idle_dollar_escape'])
   self.assertEqual(p.read_bytes(),source_bytes);self.assertEqual(normalized,untouched)
   # Source exact explicit false and unchanged command also remains admissible in synthetic fixture.
   x.cc=lambda args,gate:types.SimpleNamespace(stdout=json.dumps(model));r.BrowserRun.configuration(x)
   for name,field,value in [('app','image','redmine:latest'),('db','pull_policy','always'),('browser','platform','linux/arm64'),('browser','ports',[{'target':8080}]),('client','cap_add',['SYS_ADMIN'])]:
    z=copy.deepcopy(normalized);z['services'][name][field]=value;x.cc=lambda args,gate:types.SimpleNamespace(stdout=json.dumps(z))
    with self.assertRaises((r.v10.GateError,ValueError,TypeError)):r.BrowserRun.configuration(x)
   original_browser=model['services']['browser']
   for mutate in [lambda b:b['volumes'][0].update(bind={}),lambda b:b['volumes'][0]['bind'].update(create_host_path=True),lambda b:b['volumes'][0]['bind'].update(create_host_path=0),lambda b:b.update(command=['sleep 86400']),lambda b:b['volumes'][0].update(read_only=1)]:
    bad=copy.deepcopy(model);mutate(bad['services']['browser'])
    with self.assertRaises(r.v10.GateError):r.project_browser_rendered_config(bad,normalized,runtime)
   for mutate in [lambda b:b['volumes'][0].update(bind={'create_host_path':True}),lambda b:b['volumes'][0].update(bind={'create_host_path':0}),lambda b:b['volumes'][0].update(bind={'propagation':'rshared'}),lambda b:b['volumes'][0].pop('bind'),lambda b:b['volumes'][0].update(read_only=False),lambda b:b['volumes'][0].update(source='/var/run/docker.sock'),lambda b:b['volumes'][0].update(consistency='cached'),lambda b:b['volumes'][1].update(target='/inputs'),lambda b:b.update(command=['test "$$$(id -u)" -ge 1000; exec sleep 86400']),lambda b:b.update(command=['sleep 86400'])]:
    bad=copy.deepcopy(normalized);mutate(bad['services']['browser'])
    with self.assertRaises(r.v10.GateError):r.project_browser_rendered_config(model,bad,runtime)
   # Existing distinct canonical owned sources, not permission to create a missing source.
   missing=Path(original_browser['volumes'][0]['source']);missing.rmdir()
   with self.assertRaises((r.v10.GateError,OSError)):r.project_browser_rendered_config(model,normalized,runtime)
   missing.symlink_to(runtime/'browser-wheelhouse',target_is_directory=True)
   with self.assertRaises(r.v10.GateError):r.project_browser_rendered_config(model,normalized,runtime)
 def test_business_cleanup_methods_identical(self):
  def methods(path):
   x=ast.parse(path.read_bytes());c=next(z for z in x.body if isinstance(z,ast.ClassDef) and z.name=='BrowserRun')
   return {z.name:ast.dump(z,include_attributes=False) for z in c.body if isinstance(z,ast.FunctionDef)}
  a=methods(o.HERE/'integrated_runner.py');b=methods(o.HERE/'ecs_offline_runner.py')
  self.assertEqual(set(b)-set(a),{'inspect_oci','bind_image'});self.assertEqual({k for k in a if a[k]!=b[k]},{'__init__','configuration','_browser_current','preflight'})
 def test_host_receipt_offline_hash_binding(self):
  h={'uid':1000,'gid':1000,'groups':[121,1000],'machine_sha256':'a'*64,'boot_id_sha256':'b'*64,'socket':{'canonical':'/run/docker.sock','uid':0,'gid':121,'mode':0o660,'device':26,'inode':1000}}
  imp='c'*64;diag='d'*64
  receipt={**h,'schema':'a31-ecs-offline-host-preflight-v1','daemon_id':'daemon-mock','docker_server':'29.1.3','compose_version':'Docker Compose version 2.40.3+mock','window_start_unix_ns':100*NS,'recorded_unix_ns':300*NS,'outer_deadline_unix_ns':3700*NS,'runner_budget_seconds':3200,'resource_projection':{'cpu_count':4,'available_memory_bytes':1,'docker_free_bytes':2,'workspace_free_bytes':3},'offline_import_receipt_sha256':imp,'offline_source_lock_sha256':o.SOURCE_LOCK_SHA,'offline_persistent_import_authorized':False,'offline_persistent_import_reinspect':False,'hub_diagnosis_sha256':diag}
  with tempfile.TemporaryDirectory() as td:
   p=Path(td)/'receipt.json';p.write_bytes(canon(receipt));p.chmod(0o600)
   def args():return types.SimpleNamespace(host_preflight=p,host_preflight_sha=o.sha(p.read_bytes()),docker_host='unix:///var/run/docker.sock',expected_daemon_id='daemon-mock',budget_seconds=2700,docker='/usr/bin/docker',compose_plugin=None,import_receipt_sha=imp,import_receipt=Path('/private/import.json'),source_proof_dir=Path('/private/proofs'),browser_manifest=Path('/private/browser.json'),allow_persistent_import=False)
   with patch('ecs_offline_runner.observe_actual_host',return_value=h),patch('ecs_offline_runner.binary_identity',return_value='/usr/bin/docker'),patch('ecs_offline_runner.time.time_ns',return_value=310*NS),patch('ecs_offline_runner.oi.read_bundle',return_value=({}, {}, {'hub_diagnosis_sha256':diag,'boot_id_sha256':h['boot_id_sha256']},{})):
    self.assertEqual(r.host_preflight(args()),receipt)
    x=args();x.import_receipt_sha='0'*64
    with self.assertRaises(r.v10.GateError):r.host_preflight(x)
    x=args();x.budget_seconds=2699
    with self.assertRaises(r.v10.GateError):r.host_preflight(x)
def synthetic_config_smoke():
    """Optional real Compose JSON serialization, never a daemon or workload test."""
    from test_integration import M,G
    os.umask(0o077)
    docker=r.binary_identity('/usr/bin/docker')
    with tempfile.TemporaryDirectory(prefix='a31-compose-only-') as td:
        d=Path(td).resolve();runtime=d/'runtime'
        with patch.object(r.v10.secrets,'token_hex',side_effect=lambda n:'a'*(n*2)),patch.object(r.v10.secrets,'token_urlsafe',side_effect=lambda n:'synthetic-fixture-only-'+'x'*n):
            _,model,_=r.v10.create_runtime(runtime,M,G)
        for name in ('browser-inputs','browser-wheelhouse'):
            path=runtime/name;path.mkdir(mode=0o755);path.chmod(0o755)
        (runtime/r.SECCOMP).write_text('{"defaultAction":"SCMP_ACT_ERRNO"}')
        model['services']['browser']=r.service(runtime)
        refs={'app':alias('redmine'),'db':alias('postgres'),'client':alias('python'),'browser':o.BROWSER}
        for name,ref in refs.items():model['services'][name]['image']=ref;model['services'][name]['platform']='linux/amd64'
        r.v10.put(runtime/'compose.json',model);source_bytes=(runtime/'compose.json').read_bytes()
        sock=d/'nonexistent-docker.sock';r.require(not sock.exists(),'synthetic socket must not exist')
        env={'PATH':'/usr/bin:/bin:/usr/sbin:/sbin','HOME':str(runtime),'DOCKER_CONFIG':str(runtime/'docker-config'),'DOCKER_HOST':'unix://'+str(sock),'LANG':'C.UTF-8'}
        ver=subprocess.run([docker,'compose','version'],env=env,cwd=runtime,text=True,capture_output=True,timeout=10)
        r.require(ver.returncode==0 and ver.stdout.strip().startswith('Docker Compose version 2.40.3'),'synthetic Compose version mismatch')
        cmd=[docker,'compose','--project-directory',str(runtime),'--project-name',M,'-f',str(runtime/'compose.json')]
        calls=[]
        def cc(args,gate):
            r.require(args==['config','--format','json'] and gate=='compose-config' and not calls,'unexpected synthetic Compose invocation')
            calls.append(gate)
            p=subprocess.run(cmd+args,env=env,cwd=runtime,capture_output=True,text=True,timeout=15)
            r.require(p.returncode==0,'synthetic Compose config failed')
            return p
        result=d/'result';result.mkdir(mode=0o700)
        obj=types.SimpleNamespace(reference_by_service=refs,marker=M,gateway=G,runtime=runtime,result=result,model=model,cc=cc)
        r.BrowserRun.configuration(obj)
        projection=json.loads((result/'compose-isolation.json').read_text())['known_renderer_projection']
        r.require(len(calls)==1 and (runtime/'compose.json').read_bytes()==source_bytes and projection['rendered_omitted_create_host_path_count']==2 and projection['rendered_fixed_idle_dollar_escape'] is True,'synthetic actual normalized shape changed')
        print(json.dumps({'synthetic_full_model_gate_pass':True,'compose_version':ver.stdout.strip(),'config_rc':0,'invocations':len(calls),'known_renderer_projection':projection,'nonexistent_docker_socket_used':True,'original_model_untouched':True,'actual_ECS_or_browser_run':False},sort_keys=True))

if __name__=='__main__':
    if sys.argv[1:]==['--synthetic-config']:synthetic_config_smoke()
    else:unittest.main(verbosity=2)
