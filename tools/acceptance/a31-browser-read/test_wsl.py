#!/usr/bin/env python3
"""Pure WSL adapter checks; no Docker, service, network or real host identity."""
import ast,copy,hashlib,json,tempfile,types,unittest
from pathlib import Path
from unittest.mock import patch
import wsl_host as wh
import wsl_runner as wr
import wsl_fetch_deps as wd
from helper_origin import preflight as q

CID='a'*64
MEDIA='application/vnd.oci.image.manifest.v1+json'
CONFIG_MEDIA='application/vnd.oci.image.config.v1+json'
NS=10**9
RES={'cpu_count':4,'available_memory_bytes':8*1024**3,'docker_free_bytes':30*1024**3,'workspace_free_bytes':30*1024**3}

def sha(s):return hashlib.sha256(s).hexdigest()
def manifest_fixture():
    return {'schemaVersion':2,'mediaType':MEDIA,'config':{'mediaType':CONFIG_MEDIA,'digest':'sha256:'+'1'*64,'size':42},'layers':[{'digest':'sha256:'+'2'*64,'size':30},{'digest':'sha256:'+'3'*64,'size':20}]}

def host_fixture():
    return {'kernel_release':'6.0.0-microsoft-standard-WSL2','machine_sha256':'a'*64,'boot_id_sha256':'b'*64,'uid':1000,'gid':1000,'groups':[4,1000,1234],'docker_gid':1234,'socket':{'canonical':'/run/docker.sock','uid':0,'gid':1234,'mode':0o660,'device':26,'inode':1000},'daemon_id':'demo-mock-daemon-a','docker_server':'29.1.3','compose_version':'Docker Compose version 2.40.3+mock','docker_binary':'/usr/bin/docker','compose_binary':'/usr/libexec/docker/cli-plugins/docker-compose','storage_driver':'overlayfs','storage_driver_type':'io.containerd.snapshotter.v1'}

def chain_fixture():
    return {'manifest_digest':wh.MANIFEST,'manifest_bytes':1200,'media_type':MEDIA,'config_digest':wh.CONFIG,'config_bytes':1000,'layer_count':4,'compressed_layer_bytes':q.BROWSER_COMPRESSED}

def image_fixture(chain):
    return {'Id':wh.MANIFEST,'RepoDigests':[wh.BROWSER],'Os':'linux','Architecture':'amd64','Descriptor':{'digest':wh.MANIFEST,'mediaType':chain['media_type'],'size':chain['manifest_bytes']}}

class WSLAdapter(unittest.TestCase):
    def test_exact_raw_manifest_config_and_layers(self):
        x=manifest_fixture();raw=wh.canon(x);d='sha256:'+sha(raw);cfg=x['config']['digest']
        r=wh.validate_manifest(raw,d,cfg,50,2);self.assertEqual(r['manifest_digest'],d);self.assertEqual(r['config_digest'],cfg);self.assertEqual(r['compressed_layer_bytes'],50)
        with self.assertRaises(q.Gate):wh.validate_manifest(raw+b'\n',d,cfg,50,2)
        for mutate in [lambda z:z['config'].update(digest='sha256:'+'8'*64),lambda z:z.update(mediaType='application/vnd.oci.image.index.v1+json'),lambda z:z['layers'][1].update(digest=z['layers'][0]['digest']),lambda z:z['layers'][1].update(size=21),lambda z:z['config'].update(size=0)]:
            v=copy.deepcopy(x);mutate(v);b=wh.canon(v)
            with self.assertRaises(q.Gate):wh.validate_manifest(b,'sha256:'+sha(b),cfg,50,2)
        duplicate=raw.replace(b'"schemaVersion":2',b'"schemaVersion":2,"schemaVersion":2')
        with self.assertRaises(q.Gate):wh.validate_manifest(duplicate,'sha256:'+sha(duplicate),cfg,50,2)
    def test_containerd_exact_descriptor_not_config_id(self):
        chain=chain_fixture();img=image_fixture(chain);r=wh.check_browser_image(img,chain)
        self.assertTrue(r['manifest_to_config_link_verified']);self.assertFalse(r['raw_config_blob_independently_read'])
        for mutate in [lambda x:x.update(Id=wh.CONFIG),lambda x:x.update(Architecture='arm64'),lambda x:x.update(RepoDigests=['foreign/repo@'+wh.MANIFEST]),lambda x:x['Descriptor'].update(digest=wh.CONFIG),lambda x:x['Descriptor'].update(size=1),lambda x:x['Descriptor'].update(mediaType='application/vnd.oci.image.index.v1+json'),lambda x:x['Descriptor'].update(platform={'os':'linux','architecture':'arm64'})]:
            z=copy.deepcopy(img);mutate(z)
            with self.assertRaises(q.Gate):wh.check_browser_image(z,chain)
    def test_running_manifest_platform_cid(self):
        chain=chain_fixture();d=image_fixture(chain)['Descriptor'];d['platform']={'os':'linux','architecture':'amd64'}
        self.assertEqual(wh.check_running_image(CID,wh.MANIFEST,d,chain)['config_digest_from_verified_manifest'],wh.CONFIG)
        for cid,image,desc in [('abc',wh.MANIFEST,d),(CID,wh.CONFIG,d),(CID,wh.MANIFEST,None),(CID,wh.MANIFEST,{k:v for k,v in d.items() if k!='platform'}),(CID,wh.MANIFEST,{**d,'platform':{'os':'linux','architecture':'arm64'}}),(CID,wh.MANIFEST,{**d,'digest':wh.CONFIG})]:
            with self.assertRaises(q.Gate):wh.check_running_image(cid,image,desc,chain)
    def test_identity_binds_group_socket_machine_boot_daemon(self):
        h=host_fixture();expected=wh.identity(h);self.assertEqual(wh.require_host(h,expected),expected)
        for mutate in [lambda z:z.update(groups=[1234,1000,4]),lambda z:z.update(groups=[4,1000,1234,2000]),lambda z:z.update(machine_sha256='e'*64),lambda z:z.update(boot_id_sha256='f'*64),lambda z:z.update(daemon_id='other-daemon-mock'),lambda z:z['socket'].update(inode=999),lambda z:z['socket'].update(gid=999),lambda z:z['socket'].update(mode=0o666),lambda z:z.update(storage_driver_type='legacy'),lambda z:z.update(kernel_release='generic-linux')]:
            v=copy.deepcopy(h);mutate(v)
            with self.assertRaises(q.Gate):wh.require_host(v,expected)
    def test_receipt_fresh_budget_and_external_identity(self):
        h=host_fixture();expected=wh.identity(h);r=wh.make_receipt(h,expected,RES,100*NS,3700*NS,300*NS)
        self.assertEqual(r['runner_budget_seconds'],3090);self.assertEqual(wh.verify_receipt(r,h,expected,2700,310*NS),r)
        for b,n in [(2699,310*NS),(3100,310*NS),(2700,361*NS),(2700,290*NS),(2700,800*NS)]:
            with self.assertRaises(q.Gate):wh.verify_receipt(r,h,expected,b,n)
        v=copy.deepcopy(r);v['host']['socket']['inode']+=1
        with self.assertRaises(q.Gate):wh.verify_receipt(v,h,expected,2700,310*NS)
        with self.assertRaises(q.Gate):wh.make_receipt(h,expected,RES,100*NS,3700*NS,691*NS)
    def test_runner_full_host_gate_and_fixed_paths(self):
        h=host_fixture();expected=wh.identity(h);r=wh.make_receipt(h,expected,RES,100*NS,3700*NS,300*NS)
        with tempfile.TemporaryDirectory() as root:
            ws=Path(root);f=ws/'receipt.json';f.write_bytes(wh.canon(r));f.chmod(0o600)
            def args():return types.SimpleNamespace(host_preflight=f,host_preflight_sha=sha(f.read_bytes()),result=ws/'result-new',browser_deps=ws/'deps',docker='/usr/bin/docker',docker_host='unix:///var/run/docker.sock',compose_plugin=None,expected_daemon_id=None,expected_host_sha=expected,budget_seconds=2700)
            with patch('wsl_runner.wh.observe',return_value=(h,expected,RES,1,{})),patch('wsl_runner.time.time_ns',return_value=310*NS),patch('wsl_runner.binary_identity',side_effect=lambda x:x):
                x=args();self.assertEqual(wr.host_preflight(x),r);self.assertEqual(x.expected_daemon_id,h['daemon_id']);self.assertEqual(x.compose_plugin,h['compose_binary'])
                for field,value in [('expected_host_sha','0'*64),('expected_daemon_id','external-mock'),('docker','/tmp/docker'),('compose_plugin','/tmp/compose'),('docker_host','tcp://localhost:2375'),('browser_deps',ws/'other'/'deps'),('host_preflight_sha','0'*64),('budget_seconds',2699)]:
                    y=args();setattr(y,field,value)
                    with self.assertRaises((q.Gate,wr.v10.GateError)):wr.host_preflight(y)
    def test_browser_binding_adapter_reads_actual_owned_fields(self):
        chain=chain_fixture();x=types.SimpleNamespace(browser_manifest_chain=chain,browser_image_bindings=[],phase='fixture',isolation_violation=False)
        desc=image_fixture(chain)['Descriptor'];desc['platform']={'os':'linux','architecture':'amd64'}
        with tempfile.TemporaryDirectory() as root:
            x.result=Path(root);calls=[]
            def dc(args,label):
                calls.append(args);return types.SimpleNamespace(stdout={'{{.Id}}':CID,'{{.Image}}':wh.MANIFEST,'{{json .ImageManifestDescriptor}}':json.dumps(desc)}[args[2]])
            x.dc=dc;result=wr.BrowserRun.browser_image_binding(x,CID,'mock-owned')
            self.assertTrue(result['descriptor_verified']);self.assertEqual(len(calls),3);self.assertTrue(all(a[-1]==CID for a in calls))
            desc['digest']=wh.CONFIG
            with self.assertRaises(q.Gate):wr.BrowserRun.browser_image_binding(x,CID,'mock-owned')
            self.assertTrue(x.isolation_violation)
    def test_cache_probe_is_only_inspect_and_fail_closed(self):
        calls=[]
        def run(argv,**opts):
            calls.append(argv);self.assertEqual(argv[3:5],['image','inspect']);img=argv[-1]
            if img==wh.BROWSER:return None
            iid=img.split('@')[1] if '@' in img else 'sha256:'+'a'*64
            return '|'.join(json.dumps(x) for x in (iid,[img] if '@' in img else [],'linux','amd64',100,{'digest':iid,'mediaType':'application/vnd.oci.image.index.v1+json','size':20}))
        with patch.object(q,'run',side_effect=run):
            c=wh.cache_probe();self.assertFalse(c['browser']['present']);self.assertEqual(len(calls),5);self.assertTrue(c['redmine']['digest_verified'])
    def test_manifest_file_is_owned_private_and_exact_bytes(self):
        data=b'public synthetic metadata';chain=chain_fixture()
        with tempfile.TemporaryDirectory() as root:
            p=Path(root)/wh.MANIFEST_FILE;p.write_bytes(data);p.chmod(0o600)
            with patch.object(wh,'validate_manifest',return_value=chain) as verify:
                self.assertEqual(wh.manifest_file(p),chain);verify.assert_called_once_with(data)
                p.chmod(0o644)
                with self.assertRaises(q.Gate):wh.manifest_file(p)
                p.chmod(0o600);link=p.with_name('symlink');link.symlink_to(p)
                with self.assertRaises(q.Gate):wh.manifest_file(link)
    def test_dependency_member_set_adds_only_verified_manifest(self):
        with tempfile.TemporaryDirectory() as root:
            d=Path(root);d.chmod(0o700);w=d/'wheelhouse';w.mkdir(mode=0o700)
            name='synthetic.whl';body=b'wheel';sec=b'{"defaultAction":"SCMP_ACT_ERRNO"}'
            (w/name).write_bytes(body);(w/name).chmod(0o600)
            (d/wd.SECNAME).write_bytes(sec);(d/wd.SECNAME).chmod(0o600)
            manifest=d/wh.MANIFEST_FILE;manifest.write_bytes(b'raw fixture');manifest.chmod(0o600)
            with patch.object(q,'WHEELS',{'synthetic':('1',name,len(body),sha(body))}),patch.object(q,'SECCOMP_SIZE',len(sec)),patch.object(q,'SECCOMP_SHA',sha(sec)),patch.object(wh,'manifest_file',return_value=chain_fixture()) as check:
                self.assertTrue(wd.verify(d));check.assert_called_once_with(manifest)
                (d/'unexpected').write_text('extra')
                with self.assertRaises(q.Gate):wd.verify(d)
                (d/'unexpected').unlink();manifest.unlink()
                with self.assertRaises(q.Gate):wd.verify(d)
    def test_business_and_cleanup_unchanged(self):
        def methods(path):
            x=ast.parse(path.read_text());c=next(z for z in x.body if isinstance(z,ast.ClassDef) and z.name=='BrowserRun')
            return {z.name:ast.dump(z,include_attributes=False) for z in c.body if isinstance(z,ast.FunctionDef)}
        root=Path(__file__).parent;a=methods(root/'integrated_runner.py');b=methods(root/'wsl_runner.py')
        self.assertEqual(set(b)-set(a),{'browser_image_binding'})
        self.assertEqual({k for k in a if a[k]!=b[k]},{'__init__','_browser_current','preflight'})

if __name__=='__main__':unittest.main(verbosity=2)
