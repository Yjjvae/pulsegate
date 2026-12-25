#!/usr/bin/env python3
"""Actual frozen backend classes, pure seam + exact import-tree checks. No Docker."""
import argparse,hashlib,os,shutil,sys,tempfile,time
from pathlib import Path
from unittest.mock import Mock
from run_a32 import install_backend,verify_backend_tree,exact_manifest,BACKEND_MANIFEST
from a32_fixture import ContractError
HANDOFF='8d6f1855b482d8d8f6c056c42eaa33cbfcfe1aa4d8a5e27c2b97e2d6c96fc694'
def rejected(call):
    try:call()
    except (ContractError,ValueError,OSError):return
    raise AssertionError('unsafe fixture unexpectedly accepted')
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--backend-dir',type=Path,required=True);a=p.parse_args()
    # The source freeze may contain its own tar alongside expanded files. A
    # fresh deployment root must only contain the locked union + product tar.
    source=a.backend_dir.resolve(strict=True)
    names=exact_manifest(source,'ECS-OFFLINE-SHA256SUMS',BACKEND_MANIFEST)|exact_manifest(source,'HANDOFF-SHA256SUMS',HANDOFF)|{'ECS-OFFLINE-SHA256SUMS','HANDOFF-SHA256SUMS','base_v10/source.tar'}
    with tempfile.TemporaryDirectory(prefix='a32-backend-pure-') as td:
        parent=Path(td).resolve();dst=parent/'backend';dst.mkdir(mode=0o700)
        for n in names:
            f=dst/n;f.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(source/n,f)
        assert verify_backend_tree(dst,BACKEND_MANIFEST)==names
        shadow=dst/'ecs_offline_runner';shadow.mkdir();(shadow/'__init__.py').write_text('raise RuntimeError("shadow must never execute")\n')
        rejected(lambda:install_backend(dst,BACKEND_MANIFEST));assert 'ecs_offline_runner' not in sys.modules
        (shadow/'__init__.py').unlink();shadow.rmdir()
        extra=dst/'client.py';extra.write_text('raise RuntimeError("shadow must never execute")\n')
        rejected(lambda:verify_backend_tree(dst,BACKEND_MANIFEST));extra.unlink()
        lnk=dst/'base_v10/evil.py';lnk.symlink_to(dst/'base_v10/client.py')
        rejected(lambda:verify_backend_tree(dst,BACKEND_MANIFEST));lnk.unlink()
        os.link(dst/'base_v10/client.py',lnk)
        rejected(lambda:verify_backend_tree(dst,BACKEND_MANIFEST));lnk.unlink()
        alias=parent/'backend-alias';alias.symlink_to(dst,target_is_directory=True)
        rejected(lambda:verify_backend_tree(alias,BACKEND_MANIFEST));alias.unlink()
        dst.chmod(0o755)
        rejected(lambda:verify_backend_tree(dst,BACKEND_MANIFEST));dst.chmod(0o700)
        product=dst/'base_v10/source.tar';original=product.read_bytes()
        product.write_bytes(original+b'X')
        rejected(lambda:verify_backend_tree(dst,BACKEND_MANIFEST));product.write_bytes(original)
        assert verify_backend_tree(dst,BACKEND_MANIFEST)==names
        base,klass=install_backend(dst,BACKEND_MANIFEST)
        x=klass.__new__(klass)  # Deliberately never invoke actual runtime ctor.
        x.endpoints={'direct':{'ip':'172.21.0.2','port':3000},'proxy':{'ip':'172.21.0.3','port':8080}}
        x.client_cid='0'*64;x.creds={'authority':'a32-0123456789abcdef.test:3000'}
        x.deadline=time.monotonic()+2;x.record=Mock(side_effect=AssertionError('no actual record'))
        x.transport=Mock(side_effect=AssertionError('no actual transport'))
        for mode in ('direct','proxy'):
            c=x.client(mode)
            assert type(c) is base.v10.Client and c.mode==mode and c.origin=='http://'+x.creds['authority']
            assert c.authority==x.creds['authority'] and (c.dial_host,c.port)==(x.endpoints[mode]['ip'],x.endpoints[mode]['port'])
            assert c.target('/healthz')=='/healthz'
            rejected(lambda:c.target('http://foreign.invalid/healthz'))
        for authority in ('a31-0123456789abcdef.test:3000','a32-0123456789abcdef.test:8080','a32-0123456789abcdef.test:3000@foreign.invalid','bad.test:3000'):
            x.creds['authority']=authority
            rejected(lambda:x.client('direct'))
        x.creds['authority']='a32-0123456789abcdef.test:3000';x.endpoints['direct']['port']=8080
        rejected(lambda:x.client('direct'))
        x.transport.assert_not_called();x.record.assert_not_called()
        print('exact backend private union + source tar PASS; seven extra/shadow/link/canonical/permission/tar negatives PASS; actual inherited Client direct/proxy accept, two foreign-target + four invalid-authority + incorrect direct port denials PASS; transport never called')
    return 0
if __name__=='__main__':sys.exit(main())
