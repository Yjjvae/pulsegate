"""A3.2 actual-business candidate layered on independently admitted V3 backend.

No direct CLI for Docker. Only a separate, reviewed launcher may instantiate the
fresh backend; use --check-offline-inputs to test source. Secrets/raw streams stay
inside this process. Never call with a historical A3.1 database or real data.
"""
from pathlib import Path
from copy import deepcopy
import base64, hashlib, json, os, re, secrets, sys, time
from urllib.parse import urlsplit, parse_qsl
HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE/'contract'))
from a32_fixture import Bindings,fixture_spec,attachment_spec,attachment_bytes,snapshot_sql,MODES,ATTACHMENT_CASES,require,ContractError
from a32_oracle import Oracle,Response,canonical,seed_state_oracle,normalize_snapshot,build_cases,RID_RE
from a32_browser_contract import verify_browser_session,verify_viewer_browser_visibility
from a32_transport import generate

SEED_PHASES=('identity','key','fresh','defaults','input','settings','roles','accounts','projects','memberships','issues','visibility','complete')
def sha(b): return hashlib.sha256(b).hexdigest()
def strict_json(b):
    def pairs(xs):
        d={}
        for k,v in xs:
            require(k not in d,'duplicate_json')
            d[k]=v
        return d
    return json.loads(b,object_pairs_hook=pairs,parse_constant=lambda _:(_ for _ in ()).throw(ContractError('nonfinite_json')))
def write_safe(root,name,value):
    raw=canonical(value)+b'\n'
    require(len(raw)<=4*1024*1024 and re.fullmatch(r'[a-z0-9_-]+\.json',name) is not None,'receipt_schema')
    p=root/name
    with p.open('xb') as f:f.write(raw);f.flush();os.fsync(f.fileno())
def seed_failure_projection(stdout,rc):
    # Failure receipts contain only exact ordered enum phase records. Never
    # preserve Ruby exception/SQL/message, unknown metadata or raw stream.
    out={'success':False,'rc':rc,'raw_streams_retained':False,'partial_write_unknown':True,
         'classification':'seed_diagnostics_missing_or_invalid','completed_phases':[],'last_phase':None}
    if type(stdout) is not str or len(stdout)>=2*1024*1024:return out
    try:
        records=[strict_json(line.removeprefix('A32_PHASE ')) for line in stdout.splitlines() if line.startswith('A32_PHASE ')]
        if not records or len(records)>2*len(SEED_PHASES):return out
        completed=[];next_record=0;last=None
        for record in records:
            if type(record) is not dict or set(record)!={'phase','event'}:return out
            phase=SEED_PHASES[next_record//2] if next_record<2*len(SEED_PHASES) else None
            event='entry' if next_record%2==0 else 'success'
            if record=={'phase':phase,'event':event}:
                next_record+=1;last=phase
                if event=='success':completed.append(phase)
            elif next_record%2==1 and record=={'phase':phase,'event':'error'} and record is records[-1] and type(rc) is int and rc!=0:
                return dict(out,classification='controlled_seed_phase_failure',completed_phases=completed,last_phase=phase)
            else:return out
        return dict(out,classification='incomplete_or_metadata_invalid_seed_diagnostics',completed_phases=completed,last_phase=last)
    except Exception:return out
def parse_seed(stdout,rc,marker):
    require(type(stdout) is str and len(stdout)<2*1024*1024,'seed_output_bound')
    phase=[]; meta=[]
    for line in stdout.splitlines():
        if line.startswith('A32_PHASE '):phase.append(strict_json(line.removeprefix('A32_PHASE ')))
        elif line.startswith('A32_SEED '):meta.append(strict_json(line.removeprefix('A32_SEED ')))
    expected=[{'phase':name,'event':event} for name in SEED_PHASES for event in ('entry','success')]
    require(rc==0 and phase==expected and len(meta)==1,'seed_phase_or_metadata')
    m=meta[0];require(type(m) is dict and m.get('marker')==marker and m.get('redmine_version')=='6.1.7.stable','seed_identity')
    m={k:v for k,v in m.items() if k!='redmine_version'}
    b=Bindings(**m);b.validate();return b,phase
def normalized_target(t):
    u=urlsplit(t)
    require(not u.scheme and not u.netloc and not u.fragment and u.path.startswith('/') and not u.path.startswith('//'),'log_target')
    # Rails may represent escaped query values with equivalent percent spelling.
    static=u.path=='/favicon.ico' or u.path.startswith(('/assets/','/themes/','/plugin_assets/','/images/','/javascripts/','/stylesheets/'))
    if static and u.query:
        require(re.fullmatch(r'(?:v=)?[A-Za-z0-9._-]{1,128}',u.query) is not None,'static_query')
        return u.path,('static_version',)
    return u.path,tuple(parse_qsl(u.query,keep_blank_values=True,strict_parsing=True,encoding='utf-8',errors='strict',max_num_fields=8))
def log_access(app):
    starts={};ends={}
    for line in app.splitlines():
        ms=re.search(r'\bStarted ([A-Z]+) "([^"\r\n]+)"',line)
        me=re.search(r'\bCompleted ([0-9]{3}) ',line)
        if not(ms or me):continue
        require(not(ms and me),'ambiguous_log')
        match=ms or me; tags=re.findall(r'\[([A-Za-z0-9._-]{1,128})\]',line[:match.start()])
        require(bool(tags),'log_rid')
        rid=tags[-1]
        if ms:starts.setdefault(rid,[]).append((ms[1],normalized_target(ms[2])))
        else:ends.setdefault(rid,[]).append(int(me[1]))
    return starts,ends
def correlate_epoch(events,before,after,authority):
    require(set(before)==set(after)=={'app_stdout','app_stderr','gateway_stdout','gateway_stderr'},'log_streams')
    suffix={}
    for k in before:
        a,b=before[k],after[k];require((not a or a.endswith('\n')) and b.startswith(a),'log_rotation')
        s=b[len(a):];require(not s or s.endswith('\n'),'log_partial');suffix[k]=s
    starts,ends=log_access(suffix['app_stdout']+suffix['app_stderr'])
    olds,olde=log_access(before['app_stdout']+before['app_stderr'])
    gateway={}
    for line in (suffix['gateway_stdout']+suffix['gateway_stderr']).splitlines():
        if '"request_id"' not in line:continue
        require('{' in line,'gateway_log')
        row=strict_json(line[line.index('{'):]);rid=row.get('request_id')
        require(isinstance(rid,str) and RID_RE.fullmatch(rid) and rid not in gateway,'gateway_rid')
        gateway[rid]=row
    expected={e['rid']:e for e in events if e['rid'] is not None}
    require(len(expected)==sum(e['rid'] is not None for e in events),'duplicate_expected_rid')
    require(set(gateway)=={e['rid'] for e in events if e['mode']=='proxy'},'gateway_new_access_set')
    health={'started':0,'completed':0}
    out=[]
    for rid in set(starts)|set(ends):
        st,en=starts.get(rid,[]),ends.get(rid,[]);os_,oe=olds.get(rid,[]),olde.get(rid,[])
        if rid not in expected:
            require((st==[('GET',('/healthz',()))] and not os_ and not oe) or (not st and os_==[('GET',('/healthz',()))] and not oe),'unexpected_app_new_request')
            require(len(en)<=1 and (not en or 200<=en[0]<300) and (st or en),'health_boundary')
            health['started']+=len(st);health['completed']+=len(en)
        else:
            e=expected[rid];target=normalized_target(e['target'])
            if e.get('static_query_unarchived'):target=(target[0],('static_version',))
            require(not os_ and not oe and st==[(e['method'],target)] and en==[e['status']],'app_log_mismatch')
    for e in events:
        rid=e['rid'];static=e.get('static',False)
        if not static:require(rid in starts and rid in ends,'missing_app_log')
        else:require((rid not in starts and rid not in ends) or (rid in starts and rid in ends),'static_partial')
        row={'rid':rid,'method':e['method'],'path':urlsplit(e['target']).path,'status':e['status'],'mode':e['mode'],'static':static,'app_correlated':rid in starts}
        if e['mode']=='proxy':
            g=gateway[rid]
            require(g.get('method')==e['method'] and g.get('target')==row['path'] and type(g.get('status')) is int and g['status']==e['status'] and g.get('outcome')=='complete' and g.get('upstream')==authority and all(type(g.get(k)) is int and g[k]>=0 for k in ('bytes_in','bytes_out')),'gateway_log_mismatch')
            row['gateway_correlated']=True;row['gateway_outcome']=g['outcome'];row['gateway_bytes_in']=g['bytes_in'];row['gateway_bytes_out']=g['bytes_out']
        out.append(row)
    return {'receipts':out,'health':health,'full_delta':True,'raw_logs_retained':False}

class Business:
    """Business-only adapter. Caller owns exact private backend/preflight/cleanup.
    Constructor is not a host admission substitute; no Docker calls until actual.
    """
    def __init__(self, backend):
        self.r=backend;self.b=None;self.attempts=[];self.safe=[];self.base_files=None;self.browser_safe=[]
        readiness=[e.get('request_id') for e in backend.events if e.get('request_id') is not None]
        require(all(type(x) is str and RID_RE.fullmatch(x) for x in readiness) and len(readiness)==len(set(readiness)),'readiness_global_rid')
        self.ids=set(readiness)
    def private_write(self,root,name,value):write_safe(root,name,value)
    def check_backend(self):
        r=self.r
        require(re.fullmatch(r'a32-[0-9a-f]{16}',r.marker) and r.creds['authority']==r.marker+'.test:3000','backend_marker')
        require(r.owned is True and not r.isolation_violation and r.initial_owned_names and set(r.running_ids)=={'app','db','gateway','client','browser'} and r.db_cid==r.running_ids['db'],'backend_initial_owner')
        require(r.ownership()==r.initial_owned_names,'backend_inventory')
        require(r.dc(['info','--format','{{.ID}}'],'a32-daemon').stdout.strip()==r.daemon_id,'backend_daemon')
        for s in ('app','db','gateway','client','browser'):
            cid=r.service_cid(s,'a32-exact-'+s);require(cid==r.running_ids[s] and re.fullmatch(r'[a-f0-9]{64}',cid),'backend_cid')
            # New offline adapter actual image binding, not a classic fallback.
            r.bind_image(s,cid,'a32-image-'+s)
        r.cleanup_references(r.initial_owned_names)
        r.verify_worker_topology('a32')
    def sql(self,sql,gate):
        require(self.r.db_cid==self.r.running_ids['db'] and not self.r.isolation_violation,'db_owner')
        # Original V10 sql wraps a new read-only transaction itself.
        self.r.bind_image('db',self.r.db_cid,'a32-db-image-'+gate)
        return strict_json(self.r.sql(sql,gate))
    def seed(self):
        r=self.r; cid=r.service_cid('app','a32-seed-syntax-cid')
        require(cid==r.running_ids['app'],'seed_cid')
        p=r.dc(['exec','--user','redmine',cid,'ruby','-c','/run/a31/seed.rb'],'a32-seed-syntax',ok=False,timeout=15)
        self.private_write(r.result,'seed-syntax.json',{'rc':p.returncode,'syntax_ok':p.returncode==0 and p.stdout.strip()=='Syntax OK'})
        require(p.returncode==0 and p.stdout.strip()=='Syntax OK','seed_syntax')
        require(r.service_cid('app','a32-seed-exact-cid')==cid,'seed_cid_changed')
        try:
            seed=r.dc(['exec','-i','--user','redmine',cid,'bundle','exec','rails','runner','-e','production','/run/a31/seed.rb'],'a32-seed-once',timeout=180,ok=False,private_input=json.dumps(r.creds))
        except Exception:
            self.private_write(r.result,'seed-diagnostics.json',{'rc':None,'success':False,'raw_streams_retained':False,'partial_write_unknown':True,'classification':'seed_command_interrupted_or_unknown','completed_phases':[],'last_phase':None})
            raise
        try:self.b,phases=parse_seed(seed.stdout,seed.returncode,r.marker)
        except Exception:
            self.private_write(r.result,'seed-diagnostics.json',seed_failure_projection(seed.stdout,seed.returncode))
            raise
        self.private_write(r.result,'seed-diagnostics.json',{'rc':0,'success':True,'phases':phases,'raw_streams_retained':False})
        self.acl_seed()
        initial=self.snapshot('seed')
        norm=seed_state_oracle(self.b,initial[0]);self.base_files=initial[1]['files']
        require(not initial[1]['refs'],'seed_file_refs')
        # Only known synthetic IDs and role/permission names, no raw row bodies.
        self.private_write(r.result,'seed-binding.json',{'marker':self.b.marker,'writer_id':self.b.writer_id,'viewer_id':self.b.viewer_id,'manager_role_id':self.b.manager_role_id,'viewer_role_id':self.b.viewer_role_id,'tracker_id':self.b.tracker_id,'open_status_id':self.b.open_status_id,'closed_status_id':self.b.closed_status_id,'projects':dict(self.b.projects),'issues':dict(self.b.issues),'missing_issue_id':self.b.missing_issue_id,'safe_roles':norm['roles'],'safe_memberships':norm['memberships'],'seed_snapshot_sha256':sha(canonical(norm))})
        r.db_identity_verified=True
        return initial
    def acl_seed(self):
        b=self.b; ids=','.join(str(x) for x in sorted(b.projects.values()))
        roles=f'{b.manager_role_id},{b.viewer_role_id}'
        q=f"""SELECT json_build_object('projects',(SELECT json_agg(json_build_object('id',id,'status',status) ORDER BY id) FROM projects),'modules',(SELECT json_agg(json_build_object('project_id',project_id,'name',name) ORDER BY project_id,name) FROM enabled_modules),'member_count',(SELECT count(*) FROM members),'member_role_count',(SELECT count(*) FROM member_roles),'role_visibility',(SELECT json_agg(json_build_object('id',id,'visibility',issues_visibility) ORDER BY id) FROM roles WHERE id IN ({roles})),'missing_absent',NOT EXISTS(SELECT 1 FROM issues WHERE id={b.missing_issue_id}),'tracker_projects',(SELECT json_agg(json_build_object('project',project_id,'tracker',tracker_id) ORDER BY project_id,tracker_id) FROM projects_trackers),'settings',(SELECT json_object_agg(name,value) FROM settings WHERE name IN ('host_name','protocol','login_required','rest_api_enabled')))"""
        v=self.sql(q,'a32-seed-acl-sql')
        require(v['projects']==[{'id':i,'status':1} for i in sorted(b.projects.values())] and v['modules']==[{'project_id':i,'name':'issue_tracking'} for i in sorted(b.projects.values())],'seed_projects_modules')
        require(v['member_count']==v['member_role_count']==6 and v['missing_absent'] is True,'seed_members_missing')
        require(v['tracker_projects']==[{'project':i,'tracker':b.tracker_id} for i in sorted(b.projects.values())],'seed_tracker')
        require({x['id']:x['visibility'] for x in v['role_visibility']}.get(b.viewer_role_id)=='all','seed_viewer_role_visibility')
        require(v['settings']=={'host_name':self.r.creds['authority'],'protocol':'http','login_required':'1','rest_api_enabled':'1'},'seed_settings_sql')
        self.private_write(self.r.result,'seed-acl.json',{'exact_projects':4,'exact_members':6,'exact_tracker_modules':True,'viewer_role_visibility_all':True,'private_visibility_seed_verified':True,'missing_issue_independent_absent':True,'snapshot_sha256':sha(canonical(v))})
    def snapshot(self,label):
        b=self.b;require(b is not None,'no_bindings')
        q=snapshot_sql(b)
        require(q.startswith('BEGIN TRANSACTION READ ONLY;\n') and q.endswith(';\nCOMMIT;'),'snapshot_transaction')
        raw=self.sql(q.removeprefix('BEGIN TRANSACTION READ ONLY;\n').removesuffix(';\nCOMMIT;'),'a32-snapshot-'+label)
        n=normalize_snapshot(raw)
        paths=self.sql("SELECT COALESCE(json_agg(json_build_object('id',id,'path',CASE WHEN coalesce(disk_directory,'')='' THEN disk_filename ELSE disk_directory||'/'||disk_filename END) ORDER BY id),'[]'::json) FROM attachments",'a32-files-sql-'+label)
        require(type(paths) is list and [x['id'] for x in paths]==[x['id'] for x in n['attachments']],'file_sql_ids')
        cid=self.r.service_cid('app','a32-file-owner-'+label)
        self.r.bind_image('app',cid,'a32-file-image-'+label)
        response=self.r.dc(['exec','-i','--user','redmine',cid,'ruby','-e',(HERE/'file_proof.rb').read_text()],'a32-file-proof-'+label,timeout=20,private_input=json.dumps(paths))
        require(len(response.stdout)<262144,'file_proof_bound')
        file=strict_json(response.stdout);require(set(file)=={'files','refs'} and set(file['refs'])=={str(a['id']) for a in n['attachments']},'file_proof_schema')
        refs=file['refs'];f=file['files']
        for a in n['attachments']:
            x=refs[str(a['id'])];require(set(x)=={'path_sha256','bytes','sha256'} and x['bytes']==a['filesize'] and x['sha256']==a['digest'] and f.get(x['path_sha256'])=={'bytes':a['filesize'],'sha256':a['digest']},'file_hash_vs_sql')
        if self.base_files is not None:
            expect={**self.base_files,**{v['path_sha256']:{'bytes':v['bytes'],'sha256':v['sha256']} for v in refs.values()}}
            require(f==expect and len(f)==len(self.base_files)+len(refs),'extra_or_missing_volume_file')
        self.private_write(self.r.result,'snapshot-'+label+'.json',{'sql_sha256':sha(canonical(n)),'volume_inventory_sha256':sha(canonical(f)),'issue_count':len(n['issues']),'attachment_count':len(n['attachments']),'volume_matching_files':len(refs),'attachment_file_hashes':refs,'journal_count':len(n['journals']),'raw_rows_retained':False})
        return raw,file
    def api_request(self,mode,actor,method,target,body=None,content_type=None):
        r=self.r; ep=r.endpoints[mode]
        h={'Host':r.creds['authority'],'Accept':'application/json','User-Agent':'PulseGate-A32/1','Accept-Encoding':'identity','Connection':'close'}
        if actor in ('writer','viewer'):pw=r.creds[actor+'_password'];user=r.marker+'-'+actor
        elif actor=='invalid-synthetic':pw=secrets.token_urlsafe(24);user=r.marker+'-absent'
        else:require(actor=='anonymous','actor');pw=user=None
        if user is not None:h['Authorization']='Basic '+base64.b64encode((user+':'+pw).encode('ascii')).decode('ascii')
        if body is not None:h.update({'Content-Type':content_type,'Content-Length':str(len(body))})
        remaining=r.deadline-time.monotonic();require(remaining>1,'api_budget')
        timeout=min(15,remaining-0.25)
        cid=r.service_cid('client','a32-worker-cid');require(cid==r.client_cid,'worker_changed')
        r.bind_image('client',cid,'a32-worker-image')
        submission={'mode':mode,'authority':r.creds['authority'],'endpoints':r.endpoints,'subnet':r.subnet,'method':method,'target':target,'headers':h,'body_b64':base64.b64encode(body).decode() if body is not None else None,'timeout_s':timeout,'not_after_unix_ns':time.time_ns()+int(timeout*1e9)}
        result=r.dc(['exec','-i','--user','65532:65532',cid,'python3','-B','/opt/a31/transport_worker.py'],'a32-api-'+mode,timeout=min(timeout+4,remaining),private_input=json.dumps(submission))
        require(len(result.stdout)<=12*1024*1024,'transport_bound')
        reply=strict_json(result.stdout)
        require(reply.get('kind')=='ok','actual_transport_'+str(reply.get('kind')) if reply.get('kind') in ('connect_error','read_or_protocol_error','policy_error','deadline_error') else 'actual_transport_invalid')
        require(set(reply)=={'kind','version','status','headers','body_b64','peer','no_default_routes','isolated_routes_verified','request_body_sha256','request_content_type','framing_complete'},'transport_schema')
        require(reply['peer']==[ep['ip'],ep['port']] and reply['no_default_routes'] is True and reply['isolated_routes_verified'] is True and reply['framing_complete'] is True,'actual_transport_peer_route_framing')
        require(type(reply['headers']) is list and len(reply['headers'])<=128 and all(type(x) is list and len(x)==2 and all(type(v) is str for v in x) for x in reply['headers']),'transport_headers')
        raw=base64.b64decode(reply['body_b64'],validate=True);require(len(raw)<=8*1024*1024,'transport_body_bound')
        response=Response(mode,method,target,actor,reply['status'],tuple(tuple(x) for x in reply['headers']),raw,reply['version'],True,True,True,reply['request_body_sha256'],reply['request_content_type'])
        return response
    def one(self,oracle,key,mode,actor,method,target,verify,body=None,content_type=None):
        require(key==oracle.order[oracle.position],'actual_plan_sequence')
        label=key.replace(':','-')
        before=self.snapshot(label+'-before')[0]
        self.attempts.append({'case':key,'method':method,'attempted':True,'write_uncertain_if_transport_fails':method in ('PUT','POST')})
        self.private_write(self.r.result,'attempt-'+label+'.json',self.attempts[-1])
        try:r=self.api_request(mode,actor,method,target,body,content_type)
        except Exception:
            # Unknown write outcome is never replayed. A best-effort independent
            # read-only snapshot only in the still-verified disposable DB.
            if method in ('POST','PUT') and self.r.deadline-time.monotonic()>10:
                try:self.snapshot(label+'-unknown-after')
                except Exception:pass
            raise
        ids=[v for k,v in r.headers if k.lower()=='x-request-id'];require(len(ids)==1 and RID_RE.fullmatch(ids[0]) and ids[0] not in self.ids,'global_rid')
        self.ids.add(ids[0]);e={'rid':ids[0],'mode':mode,'method':method,'target':target,'status':r.status,'static':False}
        self.safe.append(e)
        # Preserve only safe actual status and correlation identifiers when oracle fails.
        self.private_write(self.r.result,'http-'+label+'.json',{'rid':ids[0],'mode':mode,'method':method,'path':urlsplit(target).path,'status':r.status,'actual_peer':True,'actual_framing_complete':True,'raw_retained':False})
        after=self.snapshot(label+'-after')[0]
        got=verify(r,before,after)
        receipt=got[1] if isinstance(got,tuple) else got
        self.private_write(self.r.result,'case-'+label+'.json',receipt)
        return got
    def api(self,initial):
        b=self.b;oracle=Oracle(b,initial)
        for mode in MODES:
            logs=self.r.phase_logs('a32-'+mode+'-api-before');start=len(self.safe)
            try:
                for c in build_cases(b,mode):
                    payload=canonical(c.request_json) if c.request_json is not None else c.request_body
                    self.one(oracle,mode+':'+c.key,mode,c.actor,c.method,c.target,lambda r,bf,af,c=c:oracle.verify_case(c,r,bf,af),payload,c.content_type)
                for vis in ('shared','restricted'):
                    case=mode+'-'+vis;key=mode+':'+vis+':';spec=attachment_spec(b,case)
                    up=oracle.upload_request(case)
                    handle,_=self.one(oracle,key+'upload',mode,'writer',up['method'],up['target'],lambda r,bf,af:oracle.verify_upload(case,r,bf,af),up['body'],up['content_type'])
                    aid=handle.attachment_id;req=oracle.attach_request(handle)
                    self.one(oracle,key+'attach',mode,'writer',req['method'],req['target'],lambda r,bf,af:oracle.verify_attach(handle,r,bf,af),canonical(req['json']),req['content_type'])
                    del handle,req
                    for action in ('writer-metadata','writer-download','viewer-metadata','viewer-download','wrong-filename-denied'):
                        target=f'/attachments/{aid}.json' if action.endswith('-metadata') else '/attachments/download/'+str(aid)+'/'+('wrong-' if action=='wrong-filename-denied' else '')+spec['filename']
                        actor='viewer' if action.startswith('viewer-') else 'writer'
                        self.one(oracle,key+action,mode,actor,'GET',target,lambda r,bf,af,action=action:oracle.verify_attachment_read(case,action,aid,r,bf,af,self.r.creds['authority']))
            except Exception as exc:
                self.private_write(self.r.result,'api-failure-'+mode+'.json',{'type':type(exc).__name__,'fixed_contract_gate':str(exc) if isinstance(exc,ContractError) and re.fullmatch(r'[a-z0-9_-]{1,128}',str(exc)) else None,'completed_cases':oracle.position,'raw_retained':False})
                if self.safe[start:] and self.r.deadline-time.monotonic()>8:
                    try:
                        log_end=self.r.phase_logs('a32-'+mode+'-api-failure-after')
                        self.private_write(self.r.result,'logs-'+mode+'-api-partial.json',correlate_epoch(self.safe[start:],logs,log_end,self.r.creds['authority']))
                    except Exception:
                        self.private_write(self.r.result,'logs-'+mode+'-api-failed.json',{'complete':False,'raw_retained':False})
                raise
            else:
                log_end=self.r.phase_logs('a32-'+mode+'-api-after')
                self.private_write(self.r.result,'logs-'+mode+'-api.json',correlate_epoch(self.safe[start:],logs,log_end,self.r.creds['authority']))
        final=self.snapshot('final')[0]; summary=oracle.finalize(final)
        require(summary['api_case_counts']=={m:{'attempts':35,'success':21,'expected_denial':14} for m in MODES},'exact_case_totals')
        self.private_write(self.r.result,'api-gates.json',{'all_70_actual_transport_sql_file_gate_pass':True,'oracle_summary':summary,'full_a3_2_pending_external_launcher':True})
        return summary
