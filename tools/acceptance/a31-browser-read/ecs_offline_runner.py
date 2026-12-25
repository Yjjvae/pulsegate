#!/usr/bin/env python3
"""A3.1 ECS imported-image sibling of V3; no automatic execution."""
import argparse,errno,hashlib,ipaddress,json,os,re,shutil,signal,stat,sys,tarfile,time
from pathlib import Path,PurePosixPath
from copy import deepcopy
import integrated_runner as ecs_v3
import ecs_offline_images as oi
from browser_glue import (HERE,v10,bc,IMAGE,SECCOMP,PROOF,ORIGINAL_V10,ORIGINAL_BROWSER,
    require,sha,verify_source_inputs,verify_deps,worker_inputs,service,own_model,browser_running,proof,validate_receipt,correlate_phase)

BASE,TREE=v10.BASE,v10.TREE
REDMINE,POSTGRES,PYTHON_IMAGE=v10.REDMINE,v10.POSTGRES,v10.PYTHON_IMAGE
PYTHON_VERSION=v10.PYTHON_VERSION
put=v10.put


def project_browser_rendered_config(source_model, rendered_model, runtime):
    """Project only two Compose 2.40.3 JSON serialization forms into a check copy.

    Source model and actual Compose inputs remain unchanged. Live inspect uses
    the original exact command/mount checks, not this presentation projection.
    """
    expected=service(runtime)
    source=source_model['services']['browser'];actual=rendered_model['services']['browser']
    # The source long syntax must explicitly prohibit directory creation.
    require(source['volumes']==expected['volumes'] and source['command']==expected['command'], 'browser source mount or command changed')
    require(runtime.is_absolute() and runtime.resolve(strict=True)==runtime and runtime.is_dir() and runtime.stat().st_uid==os.geteuid() and runtime.stat().st_gid==os.getegid() and stat.S_IMODE(runtime.stat().st_mode)==0o700,'browser private runtime identity')
    want={}
    for x in source['volumes']:
        require(x['read_only'] is True and type(x['bind']) is dict and set(x['bind'])=={'create_host_path'} and x['bind']['create_host_path'] is False,'browser source explicit readonly/no-create required')
        path=Path(x['source']);st=path.lstat()
        require(path.parent==runtime and path.resolve(strict=True)==path and stat.S_ISDIR(st.st_mode) and st.st_uid==os.geteuid() and st.st_gid==os.getegid() and stat.S_IMODE(st.st_mode)==0o755,'browser source bind must be existing exact private owned directory')
        want[x['target']]=(x['type'],x['source'])
    checked=deepcopy(rendered_model);volumes=checked['services']['browser']['volumes']
    require(type(volumes) is list and len(volumes)==len(want)==2,'browser rendered bind count')
    omission=0;seen=set()
    for x in volumes:
        require(type(x) is dict and set(x)=={'type','source','target','read_only','bind'} and x['target'] in want and x['target'] not in seen and (x['type'],x['source'])==want[x['target']] and x['read_only'] is True,'browser rendered bind identity')
        bind=x['bind'];require(type(bind) is dict and (not bind or (set(bind)=={'create_host_path'} and bind['create_host_path'] is False)),'browser rendered bind options')
        if not bind:omission+=1
        seen.add(x['target']);x['bind']={'create_host_path':False}
    require(seen==set(want),'browser rendered bind target set')
    # config --format json doubles dollar signs for round-trip serialization.
    # Only the one exact fixed command's known form is admissible.
    command=expected['command'];require(type(command) is list and len(command)==1 and command[0].count('$(id -u)')==1,'browser fixed command source')
    escaped=[command[0].replace('$(id -u)','$$(id -u)',1)]
    observed=actual['command'];require(observed==command or observed==escaped,'browser rendered idle command')
    checked['services']['browser']['command']=deepcopy(command)
    return checked,{'explicit_source_no_create':True,'existing_owned_readonly_bind_sources':True,'rendered_omitted_create_host_path_count':omission,'rendered_fixed_idle_dollar_escape':observed==escaped,'projection_only_for_validation':True,'original_model_used_for_up':True}

class BrowserRun(v10.Run):
    def __init__(self,args,manifest,outer_start,seccomp):
        self.expected_envelope=args.envelope;self.envelope_identity=args.envelope_identity
        try:
            super().__init__(args,manifest)
            self.started=outer_start;self.absolute_deadline=outer_start+args.budget_seconds;self.deadline=self.absolute_deadline-180
            self.seccomp=seccomp;self.expected_daemon_id=args.expected_daemon_id;self.expected_compose_version=args.expected_compose_version;self.other_before=None
            self.browser_projection=None;self.browser_phase_rids=set();self.idle_processes=None
            self.offline_bundle=args.offline_bundle;self.import_receipt_sha=args.import_receipt_sha;self.image_bindings=[];self.persistent_import_reinspection=args.persistent_import_reinspection
            self.image_refs={k:v['ref'] for k,v in self.offline_bundle[2]['images'].items()}
            self.reference_by_service={'app':self.image_refs['redmine'],'db':self.image_refs['postgres'],'client':self.image_refs['python'],'browser':IMAGE}
            self.env['PATH']='/usr/bin:/bin:/usr/sbin:/sbin'
            self.phase='stage-browser-runtime'
            self.inputs=self.runtime/'browser-inputs';self.inputs.mkdir(mode=0o755);self.inputs.chmod(0o755)
            for name,data in worker_inputs(HERE/'browser_origin').items():
                p=self.inputs/name;p.write_bytes(data);p.chmod(0o444)
            wheels=self.runtime/'browser-wheelhouse';wheels.mkdir(mode=0o755);wheels.chmod(0o755)
            for p in (args.browser_deps/'wheelhouse').iterdir():
                shutil.copyfile(p,wheels/p.name);(wheels/p.name).chmod(0o444)
            shutil.copyfile(args.browser_deps/SECCOMP,self.runtime/SECCOMP);(self.runtime/SECCOMP).chmod(0o444)
            # Copy proof independently; verify copied bytes before Docker calls.
            lock=bc.strict_json((HERE/'browser_origin/browser-dependencies.json').read_bytes())
            for w in lock['wheels']:
                require(v10.digest(wheels/w['filename'])==w['sha256'],'private wheel copy mismatch')
            require(v10.digest(self.runtime/SECCOMP)==lock['seccomp']['sha256'],'private seccomp copy mismatch')
            self.model['services']['browser']=service(self.runtime)
            for name,ref in self.reference_by_service.items():
                self.model['services'][name]['image']=ref;self.model['services'][name]['platform']='linux/amd64'
            put(self.runtime/'compose.json',self.model)
            put(self.result/'browser-input-lock.json',{'original_browser_manifest':ORIGINAL_BROWSER,'original_v10_manifest':ORIGINAL_V10,
                'worker_inputs':{p.name:v10.digest(p) for p in sorted(self.inputs.iterdir())},'images':[REDMINE,POSTGRES,PYTHON_IMAGE,IMAGE],
                'actual_browser_or_official_client_pass':False,'A3_1_full_pass':False})
            # Replace base's previous recovery-only identity at creation.
            put(self.result/'identity.json',{'project':self.marker,'scope':'new single instance internal browser login/read/API/CSS only; no old CRUD replay, no stop/restart, no external browser/hostport/tunnel or dual',
                'source_commit':BASE,'source_tree':TREE,'source_archive_sha256':v10.SOURCE_SHA,'v10_manifest':ORIGINAL_V10,'browser_manifest':ORIGINAL_BROWSER,'requested_images':[REDMINE,POSTGRES,PYTHON_IMAGE,IMAGE]})
        except Exception:
            # Constructor has not contacted Docker. Only the exact new
            # envelope/inode created by this invocation can be cleaned.
            diagnostic=constructor_cleanup(self.expected_envelope,self.envelope_identity,getattr(self,'runtime',None),getattr(self,'marker',None))
            if same_envelope(self.expected_envelope,self.envelope_identity):
                put(self.expected_envelope/'constructor-outcome.json',diagnostic)
            raise

    def configuration(self):
        model_path=self.runtime/'compose.json';require(model_path.is_file() and not model_path.is_symlink() and model_path.resolve()==model_path,'browser source model path')
        original=model_path.read_bytes();source=bc.strict_json(original)
        require(source==self.model,'browser source model bytes differ from generated model')
        data=bc.strict_json(self.cc(['config','--format','json'],'compose-config').stdout)
        require(model_path.read_bytes()==original,'browser source model changed during config render')
        checked,normalization=project_browser_rendered_config(source,data,self.runtime)
        # Strict actual references first; project only the validated image names back to
        # original V3 pins for the unchanged security/topology validator.
        for name,expected in [('app',REDMINE),('db',POSTGRES),('client',PYTHON_IMAGE),('browser',IMAGE)]:
            x=checked['services'][name];require(x['image']==self.reference_by_service[name] and x.get('platform')=='linux/amd64' and x['pull_policy']=='never','offline compose image/architecture/pull mismatch');x['image']=expected
        own_model(checked,self.marker,self.gateway,self.runtime)
        put(self.result/'compose-isolation.json',{'project':data['name'],'services':{k:{'image':v['image'],'ports':v.get('ports',[]),'networks':list(v['networks']),'pull_policy':v['pull_policy']} for k,v in data['services'].items()},'networks':data['networks'],'volume_names':sorted(data['volumes']),'known_renderer_projection':normalization,'source_model_sha256':sha(original)})

    def browser_fields(self,cid):
        def projection(field):
            return json.loads(self.dc(['inspect','--format','{{json '+field+'}}',cid],'browser-live-'+field).stdout)
        all_fields={'network':projection('.NetworkSettings.Networks'),'ports':projection('.NetworkSettings.Ports'),'mounts':projection('.Mounts')}
        paths={'bindings':'.HostConfig.PortBindings','publish_all':'.HostConfig.PublishAllPorts','user':'.Config.User','readonly':'.HostConfig.ReadonlyRootfs','tmpfs':'.HostConfig.Tmpfs','capdrop':'.HostConfig.CapDrop','capadd':'.HostConfig.CapAdd','dns':'.HostConfig.Dns','security':'.HostConfig.SecurityOpt','privileged':'.HostConfig.Privileged','devices':'.HostConfig.Devices','ipc':'.HostConfig.IpcMode','shm':'.HostConfig.ShmSize','memory':'.HostConfig.Memory','pids':'.HostConfig.PidsLimit','cpus':'.HostConfig.NanoCpus','init':'.HostConfig.Init','restart':'.HostConfig.RestartPolicy.Name','entrypoint':'.Config.Entrypoint','command':'.Config.Cmd','pid_mode':'.HostConfig.PidMode','network_mode':'.HostConfig.NetworkMode','extra_hosts':'.HostConfig.ExtraHosts','dns_search':'.HostConfig.DnsSearch','dns_options':'.HostConfig.DnsOptions'}
        all_fields['host']={k:projection(v) for k,v in paths.items()}
        return all_fields

    def browser_current(self):
        try:return self._browser_current()
        except Exception:
            self.isolation_violation=True
            raise

    def _browser_current(self):
        require(self.dc(['info','--format','{{.ID}}'],'browser-phase-daemon').stdout.strip()==self.daemon_id,'browser daemon identity')
        require(self.ownership()==self.initial_owned_names,'browser phase owner resources changed')
        cid=self.service_cid('browser','browser-phase-CID')
        require(cid==self.running_ids['browser'],'browser runtime CID changed');self.bind_image('browser',cid,'browser-phase')
        require(self.dc(['inspect','--format','{{.State.Running}}',cid],'browser-phase-running').stdout.strip()=='true','browser idle not running')
        # Actual same five endpoints and full CID/IP mapping, not a Compose claim.
        initial={x['container_id']:x['isolated_runtime']['ip'] for x in self.initial_running.values()}
        v10.exact_network_peers(self.dc(['network','inspect',self.network_id],'browser-phase-network').stdout,self.marker,self.network_id,initial)
        actual=browser_running(self.runtime,self.marker,self.network_id,self.subnet,self.browser_fields(cid),self.seccomp)
        require(actual==self.browser_projection,'browser actual runtime changed')
        lines=self.dc(['top',cid,'-eo','pid,comm'],'browser-idle-processes').stdout.splitlines()
        require(bool(lines) and lines[0].split()==['PID','COMMAND'],'browser process projection schema')
        rows=[tuple(line.split()) for line in lines[1:]]
        require(len(rows)==2 and all(len(r)==2 and r[0].isdigit() for r in rows) and {x[1] for x in rows}=={'docker-init','sleep'},'browser worker not idle or lingering process')
        rows=tuple(sorted(rows))
        if self.idle_processes is None:self.idle_processes=rows
        else:require(rows==self.idle_processes,'browser idle process identity changed')
        return cid,actual

    def inspect_oci(self,ref,selected):
        argv=['image','inspect']+(['--platform','linux/amd64'] if selected else [])+['--format',oi.FORMAT,ref]
        return oi.image_observation(self.dc(argv,'offline-image-readonly-inspect',timeout=10).stdout)

    def bind_image(self,name,cid,label):
        try:
            require(self.dc(['inspect','--format','{{.Id}}',cid],label+'-exact-cid-'+name).stdout.strip()==cid,'offline image binding CID mismatch')
            value=self.dc(['inspect','--format','{{.Image}}',cid],label+'-image-id-'+name).stdout.strip()
            desc=bc.strict_json(self.dc(['inspect','--format','{{json .ImageManifestDescriptor}}',cid],label+'-manifest-'+name).stdout)
            root,child,size,media=self.runtime_pins[name]
            result=oi.runtime_binding(cid,value,desc,root,child,size,media)
            self.image_bindings.append({'service':name,'phase':self.phase,'label':label,**result});put(self.result/'offline-image-bindings.json',self.image_bindings)
            return result
        except Exception:
            self.isolation_violation=True;raise

    def browser_identity(self,cid,actual):
        route_input=json.dumps({'expected_subnet':self.subnet,'worker_ipv4':actual['ip']})
        route=self.dc(['exec','-i','--user','pwuser',cid,'python3','-B','/inputs/route_probe.py'],'browser-route-probe',timeout=15,private_input=route_input)
        x=bc.strict_json(route.stdout)
        require(isinstance(x,dict) and set(x)=={'uid','gid','iface','verified'} and x['verified'] is True and type(x['uid']) is int and 1000<=x['uid']<=65535 and type(x['gid']) is int and 1<=x['gid']<=65535,'browser actual UID/route proof')
        # True fields derive jointly from earlier actual five-container gates,
        # exact mount/cap/security projection and this separate route proof.
        x={k:x[k] for k in ('uid','gid','iface')}
        require(actual['exact_mounts'] and actual['readonly'] and actual['private_ipc'] and actual['no_publish'] and actual['exact_seccomp'] and actual['caps_dropped'] and actual['tmpfs_bound'],'browser actual restriction proof')
        x['ip']=actual['ip'];x.update({k:True for k in bc.TRUE_KEYS})
        return x

    def snapshot(self,phase):
        # V10 original snapshot persisted rows before validation. Browser
        # supplement only stores hash/count; unknown data must never be saved.
        query="SELECT COALESCE(json_agg(row_to_json(q) ORDER BY q.id),'[]'::json) FROM (SELECT i.id,i.project_id,i.author_id,i.tracker_id,i.status_id,s.is_closed,i.subject,i.description FROM issues i JOIN issue_statuses s ON s.id=i.status_id) q"
        x=bc.strict_json(self.sql(query,'sql-'+phase));require(isinstance(x,list),'browser snapshot schema')
        h=sha(json.dumps(x,ensure_ascii=True,sort_keys=True,separators=(',',':'),allow_nan=False).encode())
        put(self.result/('sql-'+phase+'.json'),{'row_count':len(x),'projection_sha256':h,'raw_rows_archived':False})
        return x

    def phase_logs(self,label):
        require(self.deadline-time.monotonic()>3,'insufficient log-read budget')
        time.sleep(0.5)
        streams={}
        for name in ('app','gateway'):
            cid=self.running_ids[name]
            require(self.dc(['inspect','--format','{{.Id}}',cid],'log-'+label+'-exact-'+name).stdout.strip()==cid,'browser log owner CID changed')
            require(self.dc(['inspect','--format','{{.HostConfig.LogConfig.Type}}',cid],'log-'+label+'-driver-'+name).stdout.strip()=='json-file','browser log driver changed')
            r=self.dc(['logs',cid],'browser-log-read-'+name+'-'+label)
            require(len(r.stdout)+len(r.stderr)<=42*1024*1024,'browser log volume bound')
            streams[name+'_stdout']=r.stdout;streams[name+'_stderr']=r.stderr
        return streams

    def business_projection(self,phase):
        # Only exact owned disposable DB; account session tokens are deliberately
        # not queried. More business fields than V10's seed subset, safe hashes.
        query="""SELECT json_build_object('issues',COALESCE((SELECT json_agg(row_to_json(q) ORDER BY q.id) FROM (SELECT id,project_id,author_id,tracker_id,status_id,priority_id,assigned_to_id,parent_id,category_id,fixed_version_id,start_date,due_date,done_ratio,estimated_hours,created_on,updated_on,lock_version,is_private,subject,description FROM issues) q),'[]'::json),'attachments',(SELECT count(*) FROM attachments),'journals',(SELECT count(*) FROM journals),'journal_details',(SELECT count(*) FROM journal_details))"""
        x=bc.strict_json(self.sql(query,'browser-business-sql-'+phase))
        require(type(x) is dict and set(x)=={'issues','attachments','journals','journal_details'} and len(x['issues'])==1 and all(type(x[k]) is int and x[k]==0 for k in ('attachments','journals','journal_details')),'browser seed-only business projection')
        h=sha(json.dumps(x,ensure_ascii=True,sort_keys=True,separators=(',',':'),allow_nan=False).encode())
        put(self.result/('browser-db-'+phase+'.json'),{'projection_sha256':h,'issue_count':1,'attachment_count':0,'journal_count':0,'journal_detail_count':0,'session_tokens_not_queried':True})
        return x

    def browser_phase(self,mode,seed,baseline):
        self.phase='browser-'+mode+'-admission'
        require(self.deadline-time.monotonic()>330,'insufficient browser phase plus SQL/log budget')
        require(self.business_projection(mode+'-before')==baseline,'browser preceding SQL changed')
        cid,actual=self.browser_current();worker=self.browser_identity(cid,actual)
        p=proof(self.marker,mode,seed,self.endpoints[mode],worker,self.subnet,self.initial_gateway_binary)
        secret={'username':self.marker+'-writer','password':self.creds['writer_password'],'subject':seed['subject'],'description':seed['description']}
        bc.validate_contract({k:v for k,v in p.items() if k!="worker_gid"},secret)
        require(type(p["worker_gid"]) is int and 1<=p["worker_gid"]<=65535,"browser worker gid")
        raw=json.dumps(p,sort_keys=True,separators=(',',':')).encode();h=sha(raw)
        tmp=self.inputs/'runtime-proof.new';require(not tmp.exists(),'stale browser proof temp')
        tmp.write_bytes(raw);tmp.chmod(0o444);tmp.replace(self.inputs/PROOF)
        put(self.result/('browser-proof-'+mode+'.json'),p)
        before_logs=self.phase_logs(mode+'-before')
        self.phase='browser-'+mode+'-actual-read'
        # Internal worker whole-command timeout includes wheel install/exec EXIT
        # and a kill-after, separate from Python inner browser deadline.
        proc=self.dc(['exec','-i','--user','pwuser',cid,'timeout','--signal=TERM','--kill-after=5s','285s','/bin/sh','/inputs/worker-entry.sh',mode,h,'240'],'browser-'+mode+'-worker',timeout=300,ok=False,private_input=json.dumps(secret))
        del secret
        if proc.returncode!=0:
            # Preserve only fixed diagnostic identifiers. Never raw stderr or
            # browser exception text, URLs, credentials, or request data.
            diag={'worker_rc':proc.returncode,'raw_streams_retained':False,'classification':'unclassified_worker_failure'}
            try:
                x=bc.strict_json(proc.stdout)
                if type(x) is dict and type(x.get('rc')) is int and x['rc']!=0 and isinstance(x.get('phase'),str) and re.fullmatch(r'[a-z0-9_]{1,80}',x['phase']):
                    diag['classification']='controlled_worker_failure';diag['phase']=x['phase']
                    if type(x.get('bytes')) is int and 0<x['bytes']<=262144 and isinstance(x.get('result_sha256'),str) and re.fullmatch('[a-f0-9]{64}',x['result_sha256']):
                        # After completed exec, only the exactly named safe
                        # result is read and hashed; no directory traversal.
                        raw=self.dc(['exec','--user','pwuser',cid,'cat','/tmp/a31-results-'+mode+'/browser-'+mode+'.json'],'browser-'+mode+'-failure-receipt',timeout=10).stdout.encode('utf-8')
                        if len(raw)==x['bytes'] and sha(raw)==x['result_sha256']:
                            d=bc.strict_json(raw)
                            if type(d) is dict and d.get('browser_checks_pass') is False:
                                for k in ('gate','error_type'):
                                    val=d.get(k)
                                    if isinstance(val,str) and re.fullmatch(r'[A-Za-z0-9_]{1,80}',val):diag[k]=val
            except Exception:
                pass
            put(self.result/('browser-failure-'+mode+'.json'),diag)
            require(False,'browser worker exit nonzero')
        summary=bc.strict_json(proc.stdout)
        require(isinstance(summary,dict) and set(summary)=={'browser_checks_pass','phase','rc','result_sha256','bytes'} and summary['browser_checks_pass'] is True and summary['phase']=='browser_read_complete_external_gates_pending' and type(summary['rc']) is int and summary['rc']==0 and type(summary['bytes']) is int and 0<summary['bytes']<=262144 and re.fullmatch('[a-f0-9]{64}',summary['result_sha256']),'browser worker safe summary')
        self.browser_current()
        # Read only exact bounded allowlisted worker result inside private tmpfs.
        r=self.dc(['exec','--user','pwuser',cid,'cat','/tmp/a31-results-'+mode+'/browser-'+mode+'.json'],'browser-'+mode+'-read-safe-result',timeout=10).stdout.encode('utf-8')
        require(len(r)==summary['bytes'] and sha(r)==summary['result_sha256'],'browser result byte hash')
        result=bc.strict_json(r);summary['proof_sha256']=h
        seen={e['request_id'] for e in self.events if e.get('request_id') is not None}|self.browser_phase_rids
        events,css,ids=validate_receipt(result,summary,p,seen)
        # Keep browser safe record before independent later gates to preserve a
        # failure's actual new evidence; no original page/body/credentials.
        put(self.result/('browser-result-'+mode+'.json'),result)
        self.phase='browser-'+mode+'-new-log-correlation'
        after_logs=self.phase_logs(mode+'-after')
        new=correlate_phase(events,before_logs,after_logs,self.creds['authority'],seed['id'])
        require(len(new['receipts'])==len(events),'browser new log coverage')
        put(self.result/('browser-log-'+mode+'.json'),new)
        self.browser_phase_rids=ids
        require(self.business_projection(mode+'-after')==baseline,'browser business SQL mutation')
        self.expect_rows('browser-'+mode+'-seed',[seed])
        return {'http_events':len(events),'new_dynamic_app_log_correlated':sum(not e['static_asset'] for e in events),'gateway_log_correlated':sum(e['mode']=='proxy' for e in events),'css':css}

    def actual(self):
        self.configuration();self.preflight();self.verify_worker_topology('initial')
        require(self.endpoints['direct']['ip']!=self.endpoints['proxy']['ip'],'entry peers overlap')
        probe=self.client('direct')
        self.phase='app-readiness';self.wait_health(probe,'app-health-alias',probe=True)
        require(200<=probe.request('GET','/up').status<300,'native Redmine /up did not pass')
        self.phase='proxy-readiness-before-seed';self.wait_health(self.client('proxy'),'proxy-login-ready-before-seed')
        version=self.sql('SHOW server_version','postgres-version');require(re.fullmatch(r'18\.7(?:\s.*)?',version) is not None,'PostgreSQL runtime version must be 18.7')
        put(self.result/'postgres-version.json',{'server_version':version})
        require(self.service_cid('app','preseed-app')==self.running_ids['app'] and self.service_cid('db','preseed-db')==self.db_cid,'preseed service identity mismatch')
        meta=self.seed();rows=self.snapshot('seed')
        seed={'id':meta['seed_id'],'project_id':meta['project_id'],'author_id':meta['writer_id'],'tracker_id':meta['tracker_id'],'status_id':meta['open_status_id'],'is_closed':False,'subject':self.marker+'-seed 中文工单','description':'A3.1 known persisted fixture 中文'}
        require(rows==[seed],'fresh database is not exact seeded state');self.db_identity_verified=True
        baseline=self.business_projection('initial')
        direct=self.browser_phase('direct',seed,baseline)
        proxy=self.browser_phase('proxy',seed,baseline)
        require(direct['css']==proxy['css'],'browser direct/proxy CSS bytes/path mismatch')
        require(self.business_projection('final')==baseline,'browser final SQL changed')
        put(self.result/'browser-supplement-gates.json',{'direct':direct,'proxy':proxy,'fresh_seed_exact_projected_SQL_unchanged':True,
          'issue_business_mutations':0,'new_browser_read_log_correlation':True,'actual_stopped_or_restarted':False,
          'old_V9_CRUD_log_correlation':False,'actual_browser_or_official_client_full_lifecycle_pass':False,
          'host_loopback_or_ssh_tunnel':False,'dual_instance':False,'A3_1_full_pass':False})

    def ownership(self, *, initial=False):
        inv=self.resources()
        expected={'containers':{self.marker+'-'+n+'-1' for n in ('app','db','gateway','client','browser')},'networks':{self.marker+'_lab'},'volumes':{self.marker+'_dbdata',self.marker+'_attachments'}}
        queries={'containers':['ps','-a','--no-trunc','--format','{{.ID}} {{.Names}}'],'networks':['network','ls','--no-trunc','--format','{{.ID}} {{.Name}}'],'volumes':['volume','ls','--format','{{.Name}} {{.Name}}']}
        matched={}
        for kind,argv in queries.items():
            rows=self.dc(argv,'name-inventory-'+kind).stdout.splitlines();found={}
            for row in rows:
                parts=row.split();require(len(parts)==2,'unparseable Docker name inventory')
                ident,name=parts
                if name in expected[kind] or (kind=='containers' and (name.startswith(self.marker+'-') or name.startswith(self.marker+'_'))):
                    found[name]=ident
            if initial:
                require(not found and not inv[kind],'project name or label collision')
            else:
                # Inventory labels and exact names must match, including partial-start resources.
                require(set(found.values())==set(inv[kind]),'name/label inventory mismatch; refuse cleanup')
                if kind=='containers':
                    require(all(name in expected[kind] or re.fullmatch(re.escape(self.marker)+r'-gateway-run-[a-z0-9]+',name) for name in found),'unexpected owned container name')
                else: require(set(found)<=expected[kind],'unexpected owned network/volume name')
            matched[kind]=found
        return matched

    def preflight(self):
        self.daemon_id=self.dc(['info','--format','{{.ID}}'],'daemon-identity').stdout.strip()
        require(self.daemon_id==self.expected_daemon_id,'approved daemon identity mismatch')
        self.ownership(initial=True)
        self.other_before=self.other_resources_projection()
        self.owned=True
        # Unique locally tagged build, do not pull or overwrite user's images/tags.
        versions=self.dc(['version','--format','{{.Client.Version}} {{.Server.Version}}'],'docker-version').stdout.strip().split()
        compose_version=self.cc(['version'],'compose-version').stdout.strip()
        require(len(versions)==2 and versions[1]=='29.1.3' and compose_version==self.expected_compose_version and compose_version.startswith('Docker Compose version 2.40.3'),'Docker isolated-mode target version mismatch')
        put(self.result/'docker-versions.json',{'client':versions[0],'server':versions[1],'compose':compose_version})
        store=self.dc(['info','--format','{{.Driver}}|{{json .DriverStatus}}'],'offline-containerd-store').stdout.strip().split('|')
        require(len(store)==2 and store[0]=='overlayfs' and ['driver-type','io.containerd.snapshotter.v1'] in bc.strict_json(store[1]),'ECS_CONTAINERD_STORE')
        locks,proofs,loaded,chain=self.offline_bundle
        images=oi.observe_imports(self.inspect_oci,locks,proofs,loaded,chain)
        put(self.result/'offline-import-identity.json',{'images':images,'import_receipt_sha256':self.import_receipt_sha,'source_lock_sha256':oi.SOURCE_LOCK_SHA,'hub_direct_preflight_pass':False,'persistent_import_reinspection':self.persistent_import_reinspection,'hub_diagnosis_sha256':loaded['hub_diagnosis_sha256']})
        # Alias must be unique and existing official base remains untouched; gateway tag is new.
        cached=self.dc(['image','inspect',self.gateway],'exact-new-gateway-tag-absent',ok=False)
        require(cached.returncode==1 and ('No such image' in cached.stderr or 'No such object' in cached.stderr),'gateway output tag collision or unknown inspect error')
        tmp=self.runtime/'source';tmp.mkdir()
        with tarfile.open(HERE/'base_v10/source.tar','r:') as tar:
            require(len(tar.getnames())==len(set(tar.getnames())),'duplicate source archive path')
            for m in tar.getmembers():
                p=PurePosixPath(m.name)
                require(not p.is_absolute() and '..' not in p.parts and (m.isdir() or m.isfile()),'source archive unsafe')
            tar.extractall(tmp)
        original=(tmp/'Dockerfile').read_bytes();recipe=oi.derived_recipe(original,self.image_refs['ubuntu']);derived=tmp/'Dockerfile.a31-offline';require(not derived.exists(),'derived Dockerfile collision');derived.write_bytes(recipe)
        # Actual Moby v29.1.3 legacy builder prefers local. Reserved .invalid alias cannot resolve to Docker Hub.
        # Existing apt/FetchContent operations may still need network; no retry or builder fallback.
        put(self.result/'offline-build-recipe.json',{'source_commit':BASE,'original_sha256':sha(original),'derived_sha256':sha(recipe),'only_three_from_references_changed':True,'base_ref':self.image_refs['ubuntu'],'base_root_digest':locks['ubuntu']['root_digest'],'base_manifest_digest':locks['ubuntu']['manifest_digest'],'base_config_digest':proofs['ubuntu']['config_digest'],'builder':'legacy-local-preferred','buildkit_env_override_only':True,'pull_false':True,'builder_own_intermediates_rm':True,'build_network_dependencies_still_required':True})
        self.env['DOCKER_BUILDKIT']='0'
        try:self.dc(['build','--pull=false','--rm=true','--force-rm=true','--platform','linux/amd64','--target','runtime','--build-arg','PULSEGATE_ENABLE_REDIS=OFF','--label','org.opencontainers.image.revision='+BASE,'--tag',self.gateway,'-f',str(derived),str(tmp)],'build-exact-gateway',timeout=1200)
        finally:self.env.pop('DOCKER_BUILDKIT',None)
        # Recheck all named images after build and immediately before starting the project.
        observed=oi.observe_imports(self.inspect_oci,locks,proofs,loaded,chain);require(observed==images,'offline image identity changed during build')
        self.runtime_pins={}
        for name,key in [('app','redmine'),('db','postgres'),('client','python')]:
            a=images[key];self.runtime_pins[name]=(a['root']['id'],a['selected']['id'],a['selected']['descriptor_size'],a['selected']['descriptor_media_type'])
        b=images['browser'];self.runtime_pins['browser']=(b['daemon_image_id'],b['manifest_digest'],b['manifest_bytes'],b['media_type'])
        g=self.inspect_oci(self.gateway,False);g_sel=self.inspect_oci(self.gateway,True)
        require(g['RootFS']==g_sel['RootFS'] and g_sel['RootFS']['Layers'][:len(locks['ubuntu']['diff_ids'])]==locks['ubuntu']['diff_ids'] and len(g_sel['RootFS']['Layers'])>len(locks['ubuntu']['diff_ids']),'gateway actual runtime base diffids mismatch')
        require(g['Descriptor']['digest']==g['Id'] and g_sel['Descriptor']['digest']==g_sel['Id'] and oi.positive(g_sel['Descriptor']['size']) and g_sel['Descriptor']['mediaType'] in oi.MANIFEST_MEDIA,'gateway actual OCI descriptor mismatch')
        label=self.dc(['image','inspect','--format','{{index .Config.Labels "org.opencontainers.image.revision"}}',self.gateway],'gateway-source-label').stdout.strip();require(label==BASE,'gateway image revision mismatch')
        self.runtime_pins['gateway']=(g['Id'],g_sel['Id'],g_sel['Descriptor']['size'],g_sel['Descriptor']['mediaType'])
        put(self.result/'images.json',{'verified_offline_imports':images,'gateway_root':g['Id'],'gateway_selected_manifest':g_sel['Id'],'gateway_base_diffids_prefix_verified':True,'runtime_pins':self.runtime_pins})
        self.cc(['run','--rm','--no-deps','gateway','--check-config','/etc/pulsegate/config.yaml'],'gateway-check-config')
        self.cc(['up','-d','db','app','gateway','client','browser'],'start-disposable-project',timeout=300)
        owned_names=self.ownership();self.initial_owned_names=owned_names;put(self.result/'owned-names.json',owned_names)
        active=self.resources();require(len(active['containers'])==5 and len(active['networks'])==1 and len(active['volumes'])==2,'unexpected running resource count')
        put(self.result/'owned-resources.json',active)
        running={}
        network_name=self.marker+'_lab'; network_id=owned_names['networks'][network_name]
        try:
            network=self.dc(['network','inspect',network_name],'running-network-inspect').stdout
            projection=v10.validate_network_inspect(network,self.marker,network_id,active['containers']);self.network_id=network_id;self.subnet=projection['subnet']
            put(self.result/'running-network.json',projection)
        except Exception:
            self.isolation_violation=True;raise
        for name in ('db','app','gateway','client','browser'):
            ids=self.cc(['ps','-q',name],'container-id-'+name).stdout.split()
            require(len(ids)==1 and sum(x.startswith(ids[0]) for x in active['containers'])==1,'container identity mismatch')
            cid=next(x for x in active['containers'] if x.startswith(ids[0]))
            require(self.dc(['inspect','--format','{{.Id}}',ids[0]],'exact-container-id-'+name).stdout.strip()==cid,'full container identity mismatch')
            ids=[cid]
            image_id=self.dc(['inspect','--format','{{.Image}}',ids[0]],'container-image-'+name).stdout.strip()
            require(image_id==self.runtime_pins[name][0],'running image differs from pinned artifact');self.bind_image(name,cid,'initial-owned-runtime')
            driver=self.dc(['inspect','--format','{{.HostConfig.LogConfig.Type}}',ids[0]],'container-log-driver-'+name).stdout.strip()
            require(driver=='json-file','unexpected remote container log driver')
            def projection(field):
                return json.loads(self.dc(['inspect','--format','{{json '+field+'}}',ids[0]],'running-'+name+'-'+field).stdout)
            try:
                if name=='browser':
                    actual=browser_running(self.runtime,self.marker,network_id,self.subnet,self.browser_fields(ids[0]),self.seccomp);self.browser_projection=actual
                else:
                    actual=v10.validate_running(name,self.marker,self.runtime,network_id,self.subnet,projection('.Mounts'),projection('.NetworkSettings.Networks'),projection('.NetworkSettings.Ports') or {},bindings=projection('.HostConfig.PortBindings'),publish_all=projection('.HostConfig.PublishAllPorts'),user=projection('.Config.User'),readonly=projection('.HostConfig.ReadonlyRootfs'),tmpfs=projection('.HostConfig.Tmpfs'),capdrop=projection('.HostConfig.CapDrop'),security=projection('.HostConfig.SecurityOpt'),privileged=projection('.HostConfig.Privileged'),devices=projection('.HostConfig.Devices'),capadd=projection('.HostConfig.CapAdd'),dns=projection('.HostConfig.Dns'))
            except Exception:
                self.isolation_violation=True;raise
            running[name]={'container_id':ids[0],'image_id':image_id,'log_driver':driver,'isolated_runtime':actual}
            self.running_ids[name]=ids[0]
            if name=='db':self.db_cid=ids[0]
            if name=='client':self.client_cid=ids[0]
        require(len({item['isolated_runtime']['ip'] for item in running.values()})==5,'duplicate internal endpoint IP')
        self.endpoints={'direct':{'ip':running['app']['isolated_runtime']['ip'],'port':3000},'proxy':{'ip':running['gateway']['isolated_runtime']['ip'],'port':8080}}
        version_python=self.dc(['exec','--user','65532:65532',self.client_cid,'python3','--version'],'client-python-version').stdout.strip()
        require(version_python=='Python '+PYTHON_VERSION,'client runtime version changed')
        binary=self.cc(['exec','-T','gateway','sha256sum','/usr/local/bin/pulsegate'],'gateway-binary-sha').stdout.strip().split()
        require(len(binary)==2 and re.fullmatch('[a-f0-9]{64}',binary[0]) and binary[1]=='/usr/local/bin/pulsegate','gateway binary hash missing')
        version=self.cc(['exec','-T','gateway','pulsegate','--version'],'gateway-version').stdout.strip()
        require(version=='1.0.0','unexpected gateway runtime version')
        self.initial_running=running;self.initial_gateway_binary=binary[0]
        put(self.result/'running-artifacts.json',{'containers':running,'gateway_binary_sha256':binary[0],'gateway_version':version,'build_arg':'PULSEGATE_ENABLE_REDIS=OFF','client_python_version':version_python,'actual_http_endpoints':self.endpoints})

    def other_resources_projection(self):
        require(self.dc(['info','--format','{{.ID}}'],'nonowned-daemon').stdout.strip()==self.daemon_id,'non-owned inventory daemon changed')
        inventories={}
        for name,command in [('containers',['ps','-a','--no-trunc','--format','{{.ID}} {{.Names}} {{.State}}']),('networks',['network','ls','--no-trunc','--format','{{.ID}} {{.Name}}']),('volumes',['volume','ls','--format','{{.Name}}'])]:
            rows=self.dc(command,'nonowned-inventory-'+name).stdout.splitlines()
            require(all(self.marker not in x for x in rows),'non-owned snapshot taken with owned residual')
            require(len(rows)==len(set(rows)),'non-owned inventory duplicate')
            if name=='containers':
                # Nonsecret state only, no env/mounts/logs/application files.
                more=[]
                for row in rows:
                    fields=row.split();require(len(fields)==3 and re.fullmatch(r'[a-f0-9]{64}',fields[0]),'non-owned container identity schema')
                    state=self.dc(['inspect','--format','{{.Id}} {{.State.StartedAt}} {{.RestartCount}} {{.State.Status}}',fields[0]],'nonowned-container-state').stdout.strip()
                    require(state.startswith(fields[0]+' '),'non-owned state CID changed')
                    more.append(row+' '+state)
                rows=more
            inventories[name]={'count':len(rows),'sha256':sha(json.dumps(sorted(rows),separators=(',',':')).encode())}
        return inventories

    def cleanup(self):
        self.cleaning=True
        self.deadline=self.absolute_deadline
        remaining=self.deadline-time.monotonic();require(remaining>0,"cleanup budget exhausted")
        signal.setitimer(signal.ITIMER_REAL,remaining)
        result={'attempted':False,'resources_removed':False}
        try:
            if self.owned:
                result['attempted']=True
                require(self.dc(['info','--format','{{.ID}}'],'cleanup-daemon-identity').stdout.strip()==self.daemon_id,'daemon changed; refuse cleanup')
                result['before_names']=self.ownership()
                require(not self.isolation_violation,'actual isolation mismatch; automatic volume cleanup refused')
                if self.initial_owned_names is not None:require(result['before_names']==self.initial_owned_names,'owned resource identities changed; automatic cleanup refused')
                inventories=self.resources();result['before']=inventories
                result['references_before']=self.cleanup_references(result['before_names'])
                self.cc(['down','--volumes'],'cleanup-owned-project',timeout=120)
                result['after']=self.resources();result['after_names']=self.ownership();require(not any(result['after'].values()) and not any(result['after_names'].values()),'owned resources remain')
                result['resources_removed']=True
                after=self.other_resources_projection();result['other_resources_unchanged']=after==self.other_before
                put(self.result/'nonowned-resources-projection.json',{'before':self.other_before,'after':after,'same':result['other_resources_unchanged']})
                require(result['other_resources_unchanged'],'non-owned inventory changed; manual verification required')
            else: result['resources_removed']=True
        finally:
            put(self.result/'cleanup.json',result)
            # Remove only this generated private directory. Do not remove shared images.
            if result['resources_removed']:
                shutil.rmtree(self.runtime)
        return result['resources_removed']


def private_dir(path):
    require(path.is_absolute() and path.resolve()==path and path.is_dir() and not path.is_symlink(),'private host directory')
    st=path.stat();require(st.st_uid==os.getuid() and stat.S_IMODE(st.st_mode)==0o700,'private directory owner/mode')
    return st

def new_envelope(path):
    require(path.is_absolute() and path.parent==path.parent.resolve() and path.name not in ('.','..'),'result absolute private envelope path')
    private_dir(path.parent)
    path.mkdir(mode=0o700,parents=False,exist_ok=False)
    st=private_dir(path)
    return (st.st_dev,st.st_ino,st.st_uid)

def same_envelope(path,identity):
    try:
        st=private_dir(path)
        return (st.st_dev,st.st_ino,st.st_uid)==identity
    except Exception:return False

def constructor_cleanup(envelope,identity,runtime,marker):
    d={'constructor_failure':True,'daemon_contacted':False,'runtime_removed_or_absent':False,'manual_residual_check_required':True}
    if not same_envelope(envelope,identity):return d
    if runtime is None:
        d.update(runtime_removed_or_absent=True,manual_residual_check_required=False);return d
    if not isinstance(marker,str) or not v10.NAME.fullmatch(marker) or runtime.parent!=envelope or runtime.name!=marker+'-private-runtime':return d
    d['project']=marker
    if not runtime.exists() and not runtime.is_symlink():
        d.update(runtime_removed_or_absent=True,manual_residual_check_required=False);return d
    try:
        st=private_dir(runtime)
        require(st.st_dev==identity[0] and not runtime.is_mount(),'constructor runtime mount/owner mismatch')
        # Before Docker contact; no mounted descendants may be removed.
        require(all(p.is_symlink() or not p.is_mount() for p in runtime.rglob('*') if p.is_dir()),'constructor mounted descendant')
        require(same_envelope(envelope,identity),'constructor envelope changed')
        shutil.rmtree(runtime)
        require(not runtime.exists() and not runtime.is_symlink(),'constructor cleanup residual')
        d.update(runtime_removed_or_absent=True,manual_residual_check_required=False)
    except Exception:pass
    return d

def binary_identity(path):
    require(path is not None and Path(path).is_absolute(),'explicit absolute executable required')
    p=Path(path).resolve(strict=True);st=p.stat()
    require(p.is_file() and st.st_uid==0 and not (stat.S_IMODE(st.st_mode)&0o022) and os.access(p,os.X_OK),'executable not trusted system path')
    require(all(x.is_dir() and x.stat().st_uid==0 and not (stat.S_IMODE(x.stat().st_mode)&0o022) for x in p.parents),'executable ancestor writable')
    return str(p)

def check_budget(r,budget,now):
    require(all(type(r[k]) is int for k in ('window_start_unix_ns','recorded_unix_ns','outer_deadline_unix_ns','runner_budget_seconds')) and type(budget) is int and type(now) is int,'preflight budget types')
    deadline=r['outer_deadline_unix_ns']
    require(0<deadline-r['window_start_unix_ns']<=3600*10**9 and r['window_start_unix_ns']<=r['recorded_unix_ns']<=now and now-r['recorded_unix_ns']<=60*10**9,'host window/freshness mismatch')
    require(2700<=budget<=r['runner_budget_seconds']<=3300 and now+(budget+300)*10**9<=deadline,'insufficient fixed outer budget')
    return True


def observe_actual_host(docker_host):
    require(os.getuid()==os.geteuid() and os.getgid()==os.getegid(),'actual effective user/group mismatch')
    require(docker_host=='unix:///var/run/docker.sock','canonical authorized Docker socket only')
    original=Path('/var/run/docker.sock');sock=original.resolve(strict=True);st=sock.stat()
    require(not original.is_symlink() and sock==Path('/run/docker.sock') and stat.S_ISSOCK(st.st_mode) and os.access(sock,os.R_OK|os.W_OK),'actual canonical socket/access mismatch')
    try:acl=os.getxattr(sock,'system.posix_acl_access')
    except OSError as e:require(e.errno in (errno.ENODATA,errno.EOPNOTSUPP,errno.ENOTSUP),'actual socket ACL unknown')
    else:require(not acl,'actual extra socket ACL')
    return {'uid':os.getuid(),'gid':os.getgid(),'groups':sorted(set(os.getgroups())|{os.getgid()}),
            'machine_sha256':sha(Path('/etc/machine-id').read_bytes()),'boot_id_sha256':sha(Path('/proc/sys/kernel/random/boot_id').read_bytes()),
            'socket':{'canonical':str(sock),'uid':st.st_uid,'gid':st.st_gid,'mode':stat.S_IMODE(st.st_mode),'device':st.st_dev,'inode':st.st_ino}}


def host_preflight(args):
    p=args.host_preflight
    require(p is not None and p.is_absolute() and p.resolve()==p and p.is_file() and not p.is_symlink(),'private host receipt path required')
    private_dir(p.parent)
    st=p.stat();require(st.st_uid==os.getuid() and stat.S_IMODE(st.st_mode)==0o600 and st.st_size<=8192,'host receipt owner/mode/size')
    raw=p.read_bytes()
    require(isinstance(args.host_preflight_sha,str) and re.fullmatch('[a-f0-9]{64}',args.host_preflight_sha) and sha(raw)==args.host_preflight_sha,'approved host preflight receipt mismatch')
    r=bc.strict_json(raw);keys={'schema','machine_sha256','boot_id_sha256','uid','gid','groups','socket','daemon_id','docker_server','compose_version','window_start_unix_ns','recorded_unix_ns','outer_deadline_unix_ns','runner_budget_seconds','resource_projection','offline_import_receipt_sha256','offline_source_lock_sha256','offline_persistent_import_authorized','offline_persistent_import_reinspect','hub_diagnosis_sha256'}
    require(type(r) is dict and set(r)==keys and r['schema']=='a31-ecs-offline-host-preflight-v1','host receipt schema')
    observed=observe_actual_host(args.docker_host)
    require(r['uid']==observed['uid']==1000 and r['gid']==observed['gid']==1000 and r['groups']==observed['groups']==[121,1000],'host actual user/groups mismatch')
    require(r['machine_sha256']==observed['machine_sha256'] and r['boot_id_sha256']==observed['boot_id_sha256'],'host actual machine or boot mismatch')
    require(observed['socket']['canonical']=='/run/docker.sock' and observed['socket']['uid']==0 and observed['socket']['gid']==121 and observed['socket']['mode']==0o660 and r['socket']==observed['socket'],'preflight socket identity changed')
    require(r['daemon_id']==args.expected_daemon_id and r['docker_server']=='29.1.3' and isinstance(r['compose_version'],str) and r['compose_version'].startswith('Docker Compose version 2.40.3'),'preflight daemon/version mismatch')
    check_budget(r,args.budget_seconds,time.time_ns())
    rp=r['resource_projection'];require(type(rp) is dict and set(rp)=={'cpu_count','available_memory_bytes','docker_free_bytes','workspace_free_bytes'} and all(type(x) is int and x>0 for x in rp.values()),'actual host resource projection absent')
    require(args.docker=='/usr/bin/docker','approved ECS canonical Docker path only')
    args.docker=binary_identity(args.docker)
    if args.compose_plugin:args.compose_plugin=binary_identity(args.compose_plugin)
    require(r['offline_import_receipt_sha256']==args.import_receipt_sha and r['offline_source_lock_sha256']==oi.SOURCE_LOCK_SHA and oi.hexsha(r['hub_diagnosis_sha256']),'offline import binding to fresh ECS host receipt')
    require(type(r['offline_persistent_import_authorized']) is bool and r['offline_persistent_import_authorized']==args.allow_persistent_import and type(r['offline_persistent_import_reinspect']) is bool,'offline persistent import explicit authorization mismatch')
    args.offline_bundle=oi.read_bundle(args.source_proof_dir,args.import_receipt,args.import_receipt_sha,args.browser_manifest,machine=r['machine_sha256'],boot=r['boot_id_sha256'],daemon=r['daemon_id'],allow_persistent=args.allow_persistent_import)
    require(args.offline_bundle[2]['hub_diagnosis_sha256']==r['hub_diagnosis_sha256'],'offline Hub diagnostic binding')
    require(r['offline_persistent_import_reinspect']==(args.offline_bundle[2]['boot_id_sha256']!=r['boot_id_sha256']),'persistent cache boot reinspection mismatch')
    args.persistent_import_reinspection=r['offline_persistent_import_reinspect']
    return r


OFFLINE_FILES={'HANDOFF-SHA256SUMS','ECS-OFFLINE-PLAN.md','ecs_offline_images.py','ecs_offline_preflight.py','ecs_offline_runner.py','offline-source-locks.json','test_ecs_offline.py'}
def verify_handoff(expected):
    ecs_v3.verify_handoff('8d6f1855b482d8d8f6c056c42eaa33cbfcfe1aa4d8a5e27c2b97e2d6c96fc694')
    p=HERE/'ECS-OFFLINE-SHA256SUMS';require(isinstance(expected,str) and re.fullmatch('[a-f0-9]{64}',expected) and p.is_file() and not p.is_symlink() and v10.digest(p)==expected,'approved ECS offline manifest mismatch');found=set()
    for line in p.read_text().splitlines():
        h,n=line.split('  ',1);require(n in OFFLINE_FILES and n not in found and re.fullmatch('[a-f0-9]{64}',h),'ECS offline manifest member')
        f=HERE/n;require(f.is_file() and not f.is_symlink() and all(not x.is_symlink() for x in f.parents if x==HERE or HERE in x.parents) and v10.digest(f)==h,'ECS offline manifest bytes');found.add(n)
    require(found==OFFLINE_FILES and v10.digest(HERE/'offline-source-locks.json')==oi.SOURCE_LOCK_SHA,'ECS offline source lock mismatch');return True

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    mode=ap.add_mutually_exclusive_group(required=True);mode.add_argument('--execute',action='store_true');mode.add_argument('--check-offline-inputs',action='store_true')
    ap.add_argument('--authorized-window',action='store_true');ap.add_argument('--allow-persistent-import',action='store_true');ap.add_argument('--docker');ap.add_argument('--docker-host');ap.add_argument('--compose-plugin')
    ap.add_argument('--expected-handoff-manifest-sha');ap.add_argument('--expected-daemon-id');ap.add_argument('--source-proof-dir',type=Path);ap.add_argument('--import-receipt',type=Path);ap.add_argument('--import-receipt-sha');ap.add_argument('--browser-manifest',type=Path);ap.add_argument('--host-preflight',type=Path);ap.add_argument('--host-preflight-sha');ap.add_argument('--browser-deps',type=Path);ap.add_argument('--result',type=Path);ap.add_argument('--budget-seconds',type=int,default=2700)
    args=ap.parse_args();start=time.monotonic()
    try:
        verify_source_inputs()
        require(args.expected_handoff_manifest_sha,'approved ECS offline manifest required');verify_handoff(args.expected_handoff_manifest_sha)
        if args.check_offline_inputs:
            # No dependency, Docker or actual browser claim in this branch.
            print(json.dumps({'v10_selected_original_tools_and_source':True,'browser_selected_original_tools':True,'historical_plans_omitted':True,'materialized_worker_sha256':{k:sha(v) for k,v in worker_inputs(HERE/'browser_origin').items()},'actual_browser_read_pass':False,'A3_1_full_pass':False}))
            return 0
        require(args.expected_handoff_manifest_sha,'approved handoff manifest required for actual runtime')
        require(args.authorized_window and args.result is not None and args.result.is_absolute() and args.browser_deps is not None,'explicit actual window/paths required')
        require(args.docker and Path(args.docker).is_absolute() and Path(args.docker).is_file() and args.docker_host and re.fullmatch(r'unix:///[^\r\n]+',args.docker_host) and stat.S_ISSOCK(Path(args.docker_host[7:]).stat().st_mode),'only actual local authorized Docker socket')
        require(2700<=args.budget_seconds<=3300,'browser window budget')
        require(isinstance(args.expected_daemon_id,str) and re.fullmatch(r'[A-Za-z0-9:-]{8,128}',args.expected_daemon_id),'approved daemon identity required')
        require(args.source_proof_dir is not None and args.import_receipt is not None and args.browser_manifest is not None and oi.hexsha(args.import_receipt_sha),'approved offline import evidence inputs required')
        receipt=host_preflight(args);args.expected_compose_version=receipt['compose_version']
        private_dir(args.browser_deps.resolve())
        require(args.browser_deps==args.browser_deps.resolve(),'private dependency path must be canonical')
        seccomp=verify_deps(args.browser_deps)
        os.umask(0o077)
        args.envelope=args.result;args.envelope_identity=new_envelope(args.envelope);args.result=args.envelope/'result'
        # Actual host facts are private; only hash and bounded duration to the
        # retained evidence. Caller should keep private host receipt separately.
        put(args.envelope/'preflight-reference.json',{'receipt_sha256':args.host_preflight_sha,'budget_seconds':args.budget_seconds,'host_identity_rechecked':True,'resource_projection':receipt['resource_projection']})
        stage_manifest={k:sha(v) for k,v in worker_inputs(HERE/'browser_origin').items()}
        run=BrowserRun(args,stage_manifest,start,seccomp)
    except Exception as e:
        print(json.dumps({'actual_browser_read_pass':False,'A3_1_full_pass':False,'error':type(e).__name__}))
        return 1
    ok=False;cleanup_ok=False;error=None
    def interrupted(signum,frame):
        if not run.cleaning:raise InterruptedError('operator interrupt')
    signal.signal(signal.SIGTERM,interrupted);signal.signal(signal.SIGINT,interrupted)
    signal.signal(signal.SIGALRM,lambda *_: (_ for _ in ()).throw(v10.DeadlineExceeded('absolute execution deadline')))
    signal.setitimer(signal.ITIMER_REAL,max(0.001,run.deadline-time.monotonic()))
    try:
        run.actual();ok=True
    except Exception as e:
        error=type(e).__name__
        if isinstance(e,v10.GateError):error+=': '+e.args[0]
        if isinstance(e,oi.OfflineGate) and re.fullmatch(r'[A-Z0-9_]+',str(e)):error+=': '+str(e)
        if run.db_identity_verified and run.deadline-time.monotonic()>10:
            try:run.snapshot('unknown-or-failed-final')
            except Exception:pass
    finally:
        try:cleanup_ok=run.cleanup()
        except Exception:cleanup_ok=False
        finally:signal.setitimer(signal.ITIMER_REAL,0)
        put(run.result/'outcome.json',{'actual_browser_read_supplement_pass':bool(ok and cleanup_ok),'cleanup_pass':cleanup_ok,
            'phase':run.phase,'error':error,'build_termination_unconfirmed':run.build_uncertain,'handoff_requires_manual_daemon_check':bool(run.build_uncertain or not cleanup_ok),
            'actual_browser_or_official_client_full_lifecycle_pass':False,'actual_host_loopback_gateway_pass':False,'old_V9_CRUD_log_correlation':False,
            'actual_recovery_new_read_log_supplement_pass':False,'A3_1_full_pass':False,'elapsed_s':time.monotonic()-start})
    return 0 if ok and cleanup_ok else 1

if __name__=='__main__':sys.exit(main())
