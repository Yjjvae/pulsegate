#!/usr/bin/env python3
"""Pure local tests only; no Docker, real network, host identity or ECS APIs."""
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import preflight as q
import fetch_browser_deps as f

NS=10**9

class PureChecks(unittest.TestCase):
    def test_budget_exact(self):
        start=100*NS; end=start+3600*NS
        self.assertEqual(q.budget(start,end,start),3300)
        self.assertEqual(q.budget(start,end,start+600*NS),2700)
        self.assertEqual(q.budget(start,end,start+599*NS+NS-1),2700)
        with self.assertRaisesRegex(q.Gate,'WINDOW_TOO_SHORT'): q.budget(start,end,start+600*NS+1)
    def test_budget_boundary(self):
        for start,end,now in ((5*NS,3606*NS,6*NS),(5*NS,100*NS,4*NS),(5*NS,5*NS,5*NS)):
            with self.assertRaisesRegex(q.Gate,'WINDOW_BOUNDARY'): q.budget(start,end,now)
    def test_receipt_handoff_reserve(self):
        start=100*NS;end=start+3600*NS
        self.assertEqual(q.budget(start,end,start+590*NS+10*NS),2700)
        with self.assertRaises(q.Gate):q.budget(start,end,start+590*NS+10*NS+1)
    def test_json_duplicate(self):
        with self.assertRaisesRegex(q.Gate,'DUPLICATE_JSON_KEY'):q.json_unique(b'{"a":1,"a":2}')
    def sample(self):
        entry=q.WHEELS['playwright'];v,n,s,h=entry
        return entry,{'info':{'version':v},'urls':[{'filename':n,'size':s,'digests':{'sha256':h},'packagetype':'bdist_wheel','yanked':False,'url':'https://files.pythonhosted.org/packages/aa/bb/'+n}]}
    def test_official_wheel(self):
        entry,x=self.sample();self.assertTrue(q.wheel_meta('playwright',entry,x).endswith(entry[1]))
    def test_invalid_wheels(self):
        for key,bad in [('url','https://files.pythonhosted.org.evil.test/packages/a'),('url','http://files.pythonhosted.org/packages/a'),('size',1),('digests',{'sha256':'0'*64}),('yanked',True),('filename','other.whl')]:
            entry,x=self.sample();x['urls'][0][key]=bad
            with self.assertRaises(q.Gate):q.wheel_meta('playwright',entry,x)
        entry,x=self.sample();x['urls'].append(dict(x['urls'][0]));
        with self.assertRaises(q.Gate):q.wheel_meta('playwright',entry,x)
    def test_registry_head_pinned(self):
        ref=q.PINS['browser'][1]
        with patch.object(q,'request',return_value=(b'',{'docker-content-digest':ref})) as r:
            self.assertEqual(q.manifest_head(q.MCR,q.PINS['browser'][0],ref),ref)
            self.assertEqual(r.call_args.kwargs['method'],'HEAD');self.assertEqual(r.call_args.kwargs['limit'],0)
        with patch.object(q,'request',return_value=(b'',{'docker-content-digest':'sha256:'+'0'*64})):
            with self.assertRaisesRegex(q.Gate,'REGISTRY_PIN_MISMATCH'):q.manifest_head(q.MCR,q.PINS['browser'][0],ref)
    def test_dependency_lock_synthetic_fixture(self):
        obj={'image':{'manifest_sha256':q.PINS['browser'][1].split(':')[1],'config_sha256':q.BROWSER_CONFIG.split(':')[1],'platform':'linux/amd64'},'wheel_total_bytes':q.WHEEL_BYTES,'wheels':[{'project':k,'version':v[0],'filename':v[1],'bytes':v[2],'sha256':v[3]} for k,v in q.WHEELS.items()],'seccomp':{'filename':f.SECNAME,'bytes':q.SECCOMP_SIZE,'sha256':q.SECCOMP_SHA,'url':q.SECCOMP_URL}}
        data=json.dumps(obj).encode()
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as t:
            lock=Path(t)/'fixture.json';lock.write_bytes(data);self.assertEqual(len(f.check_lock(lock,q.sha(data))['wheels']),4)
            with self.assertRaisesRegex(q.Gate,'DEP_LOCK_HASH'):f.check_lock(lock,'0'*64)
        self.assertEqual(sum(v[2] for v in q.WHEELS.values()),q.WHEEL_BYTES)
    def test_stream_and_no_overwrite(self):
        data=bytes(range(256))*2; digest=hashlib.sha256(data).hexdigest()
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as t:
            p=Path(t)/'fixture.whl';f.write_stream(io.BytesIO(data),p,len(data),digest);self.assertEqual(p.read_bytes(),data)
            with self.assertRaises(q.Gate):f.write_stream(io.BytesIO(data),p,len(data),digest)
            bad=Path(t)/'wrong.whl';
            with self.assertRaisesRegex(q.Gate,'DEP_SIZE_OR_HASH'):f.write_stream(io.BytesIO(data),bad,len(data),'0'*64)
            self.assertFalse(bad.exists());self.assertTrue(bad.with_name('wrong.whl.partial').exists())
    def test_private_modes(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as t:
            root=Path(t);root.chmod(0o700);self.assertTrue(f.private_mode(root,0o700));root.chmod(0o755);self.assertFalse(f.private_mode(root,0o700));root.chmod(0o700)
            item=root/'item';item.write_bytes(b'public');item.chmod(0o600);self.assertTrue(f.private_mode(item,0o600));item.chmod(0o644);self.assertFalse(f.private_mode(item,0o600))
            link=root/'symlink';link.symlink_to(item);self.assertFalse(f.private_mode(link,0o600))
    def test_docker_path_lock(self):
        with patch.object(q,'root_secure_path',return_value=q.SYSTEM_DOCKER) as check:
            self.assertEqual(q.docker_path('/usr/bin/docker'),q.SYSTEM_DOCKER)
            check.assert_called_once_with(q.SYSTEM_DOCKER,executable=True)
            for bad in ('docker','/tmp/docker','/usr/local/bin/docker','/usr/bin/../bin/docker'):
                with self.assertRaisesRegex(q.Gate,'DOCKER_SYSTEM_PATH_ONLY'):q.docker_path(bad)
        self.assertEqual(q.GROUPS,[121,1000])
    def test_root_secure_path(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as t:
            p=Path(t);f=p/'docker';f.write_bytes(b'fake');f.chmod(0o777)
            with self.assertRaisesRegex(q.Gate,'TRUSTED_PATH_OWNER_MODE'):q.root_secure_path(f,executable=True)
            link=p/'sym';link.symlink_to(f)
            with self.assertRaisesRegex(q.Gate,'TRUSTED_PATH_CANONICAL'):q.root_secure_path(link,executable=True)
    def test_private_workspace_strict_parent(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as t, patch.object(q,'root_secure_path') as root:
            home=Path(t); home.chmod(0o700);w=home/'w';w.mkdir(mode=0o700)
            self.assertEqual(q.private_workspace(home,w,os.geteuid(),os.getegid()).st_ino,w.stat().st_ino)
            root.assert_called_once_with(home.parent)
            nested=w/'other';nested.mkdir(mode=0o700)
            with self.assertRaisesRegex(q.Gate,'WORKSPACE_DIRECT_HOME_CHILD'):q.private_workspace(home,nested,os.geteuid(),os.getegid())
            link=home/'link';link.symlink_to(w)
            with self.assertRaisesRegex(q.Gate,'WORKSPACE_DIRECT_HOME_CHILD'):q.private_workspace(home,link,os.geteuid(),os.getegid())
            w.chmod(0o755)
            with self.assertRaisesRegex(q.Gate,'PRIVATE_WORKSPACE_OWNER_MODE'):q.private_workspace(home,w,os.geteuid(),os.getegid())
            w.chmod(0o700);home.chmod(0o777)
            with self.assertRaisesRegex(q.Gate,'HOME_PRIVATE_PARENT'):q.private_workspace(home,w,os.geteuid(),os.getegid())
    def test_overflow(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as t:
            p=Path(t)/'fixture.whl'
            with self.assertRaisesRegex(q.Gate,'DEP_SIZE_OVERFLOW'):f.write_stream(io.BytesIO(b'xxx'),p,2,q.sha(b'xx'))
            self.assertFalse(p.exists())

if __name__=='__main__':unittest.main(verbosity=2)
