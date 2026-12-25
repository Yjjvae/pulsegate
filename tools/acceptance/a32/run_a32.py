#!/usr/bin/env python3
"""A3.2 candidate launcher. Exact independently bound ECS offline V1 backend.
Offline check is safe. Actual run requires separate review and explicit window.
"""
import argparse,hashlib,inspect,json,os,re,signal,stat,sys,textwrap,time
from pathlib import Path,PurePosixPath
from a32_live import Business,generate,require,sha,write_safe
from a32_browser_host import execute as browser_execute
HERE=Path(__file__).resolve().parent
BACKEND_MANIFEST='096e4a2e63712bf544c8028d684012351fdaf22afe98cea47d639bcc832f160c'
ORIGINAL_CONTRACT='8001d744f329a6374a4277d7f47511f7ea1d9af159f8aab6306b5a779c3f0319'
def exact_manifest(root,name,want):
    mf=root/name
    require(mf.is_file() and not mf.is_symlink() and mf.resolve()==mf,'manifest_path')
    raw=mf.read_bytes();require(sha(raw)==want,'manifest_sha')
    seen=set()
    for line in raw.decode().splitlines():
        h,n=line.split('  ',1);p=PurePosixPath(n)
        require(re.fullmatch(r'[a-f0-9]{64}',h) and not p.is_absolute() and '..' not in p.parts and n not in seen,'manifest_entry')
        f=root/n;require(f.is_file() and not f.is_symlink() and f.resolve()==f and sha(f.read_bytes())==h,'manifest_member')
        seen.add(n)
    return seen
def verify_self(expected):
    require(re.fullmatch(r'[a-f0-9]{64}',expected or '') is not None,'expected_a32_manifest')
    names=exact_manifest(HERE,'SHA256SUMS',expected)
    want={'README.md','a32-browser-entry.sh','a32_browser_host.py','a32_browser_probe.py','a32_live.py','a32_transport.py','contract/PLAN.md','contract/SHA256SUMS','contract/SOURCE-LOCK.json','contract/a32_browser_contract.py','contract/a32_fixture.py','contract/a32_oracle.py','contract/test_a32.py','file_proof.rb','reference/browser_contract.py','reference/network_guard.py','reference/transport_worker_v10.py','run_a32.py','seed_a32.rb','test_live.py','test_backend_seams.py'}
    require(names==want and {x.relative_to(HERE).as_posix() for x in HERE.rglob('*') if x.is_file()}==want|{'SHA256SUMS'} and all(not x.is_symlink() for x in HERE.rglob('*')),'source_exact_member_set')
    exact_manifest(HERE/'contract','SHA256SUMS',ORIGINAL_CONTRACT)
    return generate(HERE/'reference/transport_worker_v10.py')
def verify_backend_tree(root,expected):
    require(root.is_absolute() and root.resolve(strict=True)==root and root.is_dir() and expected==BACKEND_MANIFEST,'backend_exact_scope')
    uid,gid=os.geteuid(),os.getegid()
    st=root.lstat()
    require(stat.S_ISDIR(st.st_mode) and st.st_uid==uid and st.st_gid==gid and stat.S_IMODE(st.st_mode)==0o700,'backend_private_owner_mode')
    original_handoff='8d6f1855b482d8d8f6c056c42eaa33cbfcfe1aa4d8a5e27c2b97e2d6c96fc694'
    # Two manifest bytes and every listed member are exact. Source archive
    # is intentionally omitted from the source-only transfer and must exist
    # as a separately reconstructed exact Git archive before any import.
    for n in ('ECS-OFFLINE-SHA256SUMS','HANDOFF-SHA256SUMS'):
        st=(root/n).lstat()
        require(stat.S_ISREG(st.st_mode) and st.st_uid==uid and st.st_gid==gid and st.st_nlink==1 and not stat.S_IMODE(st.st_mode)&0o022,'backend_manifest_owner')
    wanted=exact_manifest(root,'ECS-OFFLINE-SHA256SUMS',expected)|exact_manifest(root,'HANDOFF-SHA256SUMS',original_handoff)|{'ECS-OFFLINE-SHA256SUMS','HANDOFF-SHA256SUMS','base_v10/source.tar'}
    archive=root/'base_v10/source.tar'
    require(archive.is_file() and not archive.is_symlink() and archive.resolve()==archive and sha(archive.read_bytes())=='f129de943e0d86314e248c77487ca17e2a80bf3ff1c825bde0a6f72b47fcaf13','backend_exact_product_archive')
    dirs={p.as_posix() for n in wanted for p in PurePosixPath(n).parents if p!=PurePosixPath('.')}
    gotfiles=set();gotdirs=set()
    def no_skip(err):raise err
    for parent,dnames,fnames in os.walk(root,topdown=True,followlinks=False,onerror=no_skip):
        here=Path(parent)
        for n in dnames+fnames:
            item=here/n;rel=item.relative_to(root).as_posix();st=item.lstat()
            require(item.resolve(strict=True)==item and st.st_uid==uid and st.st_gid==gid and not stat.S_IMODE(st.st_mode)&0o022,'backend_member_private')
            if stat.S_ISDIR(st.st_mode):
                require(rel in dirs,'backend_unknown_directory');gotdirs.add(rel)
            else:
                require(stat.S_ISREG(st.st_mode) and st.st_nlink==1 and rel in wanted,'backend_unknown_or_linked_file');gotfiles.add(rel)
    require(gotfiles==wanted and gotdirs==dirs,'backend_exact_member_tree')
    return wanted
def install_backend(root,expected):
    verify_backend_tree(root,expected)
    # A dedicated A32 process may not reuse a foreign cached backend module.
    require(not any(k in sys.modules for k in ('ecs_offline_runner','ecs_offline_images','integrated_runner','browser_glue','run_a31','client','browser_contract')),'backend_preexisting_module')
    sys.path.insert(0,str(root))
    import ecs_offline_runner as backend
    require(Path(backend.__file__).resolve()==root/'ecs_offline_runner.py','backend_import_path')
    backend.verify_source_inputs();backend.verify_handoff(expected)
    # Dedicated A3.2 process only, no in-place change to historical source.
    # Derive exactly two identifier literals from the hash-verified V10 ctor.
    v10=backend.v10;source=textwrap.dedent(inspect.getsource(v10.Run.__init__))
    a="self.marker = 'a31-' + secrets.token_hex(8)"
    b="self.gateway = 'pulsegate-a31:' + self.marker"
    require(source.count(a)==source.count(b)==1,'backend_constructor_seams')
    derived=source.replace(a,a.replace('a31-','a32-'),1).replace(b,b.replace('a31:','a32:'),1)
    ns={};exec(compile(derived,'<reviewed-a32-constructor-seams>','exec'),v10.Run.__init__.__globals__,ns)
    require(v10.NAME.pattern==r'a31-[a-f0-9]{16}\Z','backend_name_regex')
    # Run.client returns the imported base Client, whose constructor also
    # has an independent literal authority guard. Derive exactly that one
    # guard after the same reviewed backend hash verification. No HTTP,
    # request methods, cookies, timeout or transport implementation changes.
    client_file=root/'base_v10/client.py'
    require(Path(inspect.getsourcefile(v10.Client.__init__)).resolve()==client_file and sha(client_file.read_bytes())=='025164f9f550335b48fe8e8be04d9fecfa4d415f109d8144e5e0bc3dca6d5492','backend_client_exact_file')
    client_source=textwrap.dedent(inspect.getsource(v10.Client.__init__))
    old_authority='a31-[a-f0-9]{16}\\.test:3000'
    require(client_source.count(old_authority)==1,'backend_client_authority_seam')
    client_derived=client_source.replace(old_authority,old_authority.replace('a31-','a32-'),1)
    client_ns={};exec(compile(client_derived,'<reviewed-a32-client-authority-seam>','exec'),v10.Client.__init__.__globals__,client_ns)
    v10.NAME=re.compile(r'a32-[a-f0-9]{16}\Z');v10.Run.__init__=ns['__init__'];v10.Client.__init__=client_ns['__init__']
    class A32Run(backend.BrowserRun):
        def __init__(self,args,manifest,start,seccomp,worker):
            super().__init__(args,manifest,start,seccomp)
            try:
                require(re.fullmatch(r'a32-[0-9a-f]{16}',self.marker) is not None,'constructor_derived_marker')
                def replace(dest,data,expected):
                    require(dest.resolve()==dest and dest.is_file() and not dest.is_symlink() and sha(dest.read_bytes())==expected,'private_copy_original')
                    temp=dest.with_name(dest.name+'.a32-new')
                    with temp.open('xb') as f:f.write(data)
                    temp.chmod(0o444);temp.replace(dest)
                replace(self.runtime/'seed.rb',(HERE/'seed_a32.rb').read_bytes(),sha((root/'base_v10/seed.rb').read_bytes()))
                replace(self.runtime/'transport_worker.py',worker,sha((root/'base_v10/transport_worker.py').read_bytes()))
                additions={n:(HERE/n).read_bytes() for n in ('a32_browser_probe.py','a32-browser-entry.sh')}
                for name in ('a32_fixture.py','a32_oracle.py','a32_browser_contract.py'):additions[name]=(HERE/'contract'/name).read_bytes()
                for n,data in additions.items():
                    dest=self.inputs/n
                    with dest.open('xb') as f:f.write(data)
                    dest.chmod(0o444)
                write_safe(self.result,'a32-source-inputs.json',{'backend_manifest':expected,'constructor_original_sha256':sha(source.encode()),'constructor_generated_sha256':sha(derived.encode()),'client_constructor_original_sha256':sha(client_source.encode()),'client_constructor_generated_sha256':sha(client_derived.encode()),'seed_sha256':sha((self.runtime/'seed.rb').read_bytes()),'transport_sha256':sha(worker),'browser_files':{k:sha(v) for k,v in additions.items()},'fixture_contract_manifest':ORIGINAL_CONTRACT})
                self.business=None
            except Exception:
                # The inherited constructor has not contacted Docker. Reuse its
                # inode/marker-checked private generated-runtime cleanup only.
                outcome=backend.constructor_cleanup(self.expected_envelope,self.envelope_identity,self.runtime,self.marker)
                if backend.same_envelope(self.expected_envelope,self.envelope_identity):
                    backend.put(self.expected_envelope/'a32-constructor-outcome.json',outcome)
                raise
        def actual(self):
            self.configuration();self.preflight();self.verify_worker_topology('initial')
            self.phase='a32-app-readiness';probe=self.client('direct')
            self.wait_health(probe,'app-health-alias',probe=True);require(200<=probe.request('GET','/up').status<300,'redmine_up')
            self.phase='a32-proxy-readiness';self.wait_health(self.client('proxy'),'proxy-login-ready-before-seed')
            require(re.fullmatch(r'18\.7(?:\s.*)?',self.sql('SHOW server_version','postgres-version')) is not None,'postgres_version')
            self.business=Business(self);self.business.check_backend()
            self.phase='a32-seed';seed=self.business.seed()
            self.phase='a32-browser';browser_execute(self.business,seed)
            self.phase='a32-api';summary=self.business.api(seed[0])
            require(len(self.business.browser_safe)==4 and sum(x['attempts'] for x in summary['api_case_counts'].values())==70,'a32_scope_complete')
            self.phase='a32-business-complete'
        def snapshot(self,phase):
            require(self.business is not None and self.business.b is not None,'a32_snapshot_not_seeded')
            return self.business.snapshot(phase)
    return backend,A32Run
def main():
    ap=argparse.ArgumentParser(description=__doc__);mode=ap.add_mutually_exclusive_group(required=True);mode.add_argument('--execute',action='store_true');mode.add_argument('--check-offline-inputs',action='store_true')
    ap.add_argument('--expected-a32-sha',required=True);ap.add_argument('--backend-dir',type=Path);ap.add_argument('--expected-backend-manifest-sha')
    ap.add_argument('--authorized-window',action='store_true');ap.add_argument('--allow-persistent-import',action='store_true')
    ap.add_argument('--docker');ap.add_argument('--docker-host');ap.add_argument('--compose-plugin');ap.add_argument('--expected-daemon-id')
    ap.add_argument('--source-proof-dir',type=Path);ap.add_argument('--import-receipt',type=Path);ap.add_argument('--import-receipt-sha');ap.add_argument('--browser-manifest',type=Path)
    ap.add_argument('--host-preflight',type=Path);ap.add_argument('--host-preflight-sha');ap.add_argument('--browser-deps',type=Path);ap.add_argument('--result',type=Path);ap.add_argument('--budget-seconds',type=int,default=2700)
    args=ap.parse_args();start=time.monotonic()
    try:
        worker=verify_self(args.expected_a32_sha)
        if args.check_offline_inputs:
            print(json.dumps({'contract_lock_verified':True,'generated_transport_sha256':sha(worker),'actual_A3_2_permission_attachment_browser_pass':False,'actual_A3_2_full_pass':False}));return 0
        require(args.authorized_window and args.backend_dir and args.expected_backend_manifest_sha==BACKEND_MANIFEST and args.result and args.result.is_absolute() and args.browser_deps,'explicit_admission')
        require(args.docker and Path(args.docker).is_absolute() and args.docker_host=='unix:///var/run/docker.sock' and stat.S_ISSOCK(Path(args.docker_host[7:]).stat().st_mode),'docker_local')
        require(2700<=args.budget_seconds<=3300 and re.fullmatch(r'[A-Za-z0-9:-]{8,128}',args.expected_daemon_id or ''),'budget_daemon')
        require(args.source_proof_dir and args.import_receipt and args.browser_manifest and re.fullmatch(r'[a-f0-9]{64}',args.import_receipt_sha or ''),'offline_proofs')
        backend,Run=install_backend(args.backend_dir,args.expected_backend_manifest_sha)
        # Exact parent receipt parser: user/boot/socket/daemon/persistent/reinspect;
        # fresh window and budget. No manual replacement or fallback.
        args.expected_handoff_manifest_sha=args.expected_backend_manifest_sha
        receipt=backend.host_preflight(args);args.expected_compose_version=receipt['compose_version']
        backend.private_dir(args.browser_deps.resolve());require(args.browser_deps.resolve()==args.browser_deps,'deps_canonical');seccomp=backend.verify_deps(args.browser_deps)
        os.umask(0o077);args.envelope=args.result;args.envelope_identity=backend.new_envelope(args.envelope);args.result=args.envelope/'result'
        backend.put(args.envelope/'a32-preflight-reference.json',{'receipt_sha256':args.host_preflight_sha,'budget_seconds':args.budget_seconds,'host_identity_rechecked':True,'resource_projection':receipt['resource_projection']})
        manifest={k:sha(v) for k,v in backend.worker_inputs(args.backend_dir/'browser_origin').items()}
        run=Run(args,manifest,start,seccomp,worker)
    except Exception as e:
        print(json.dumps({'actual_A3_2_permission_attachment_browser_pass':False,'actual_A3_2_full_pass':False,'error_type':type(e).__name__}));return 1
    ok=False;cleanup=False;failure=None
    def interrupt(*_):
        if not run.cleaning:raise InterruptedError('operator_interrupt')
    signal.signal(signal.SIGTERM,interrupt);signal.signal(signal.SIGINT,interrupt)
    signal.signal(signal.SIGALRM,lambda *_:(_ for _ in ()).throw(backend.v10.DeadlineExceeded('absolute_deadline')))
    signal.setitimer(signal.ITIMER_REAL,max(.001,run.deadline-time.monotonic()))
    try:
        run.actual();ok=True
    except Exception as e:
        failure={'type':type(e).__name__,'fixed_contract_gate':str(e) if type(e).__name__=='ContractError' and re.fullmatch(r'[a-z0-9_-]{1,128}',str(e)) else None}
        if run.db_identity_verified and run.deadline-time.monotonic()>10:
            try:run.snapshot('failed-final')
            except Exception:pass
    finally:
        try:cleanup=run.cleanup()
        except Exception:cleanup=False
        finally:signal.setitimer(signal.ITIMER_REAL,0)
        backend.put(run.result/'outcome.json',{'actual_A3_2_permission_attachment_browser_pass':bool(ok and cleanup),'actual_A3_2_full_pass':False,'cleanup_pass':bool(cleanup),'phase':run.phase,'failure':failure,'build_termination_unconfirmed':run.build_uncertain,'handoff_requires_manual_daemon_check':bool(run.build_uncertain or not cleanup),'new_api_attempts':len(run.business.attempts) if run.business else 0,'new_browser_sessions_complete':len(run.business.browser_safe) if run.business else 0,'issue_positive_crud_replayed':False,'historical_V9_logs_recreated':False,'actual_browser_host_loopback_or_tunnel':False,'A3_release_pass':False,'elapsed_s':time.monotonic()-start})
    return 0 if ok and cleanup else 1
if __name__=='__main__':sys.exit(main())
