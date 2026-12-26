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
from a32_oracle import Oracle,Response,canonical,seed_state_oracle,normalize_snapshot,build_cases,RID_RE,issue_timestamp_shape_summary,timestamp_storage_projection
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

# Exact 6.1.7 official loader roles; only synthetic global issue/create/upload
# grants are removed, and the original actor, HTTP, SQL and file gates stay.
_NONMEMBER_DEFAULT=tuple(sorted('view_issues add_issues add_issue_notes save_queries view_gantt view_calendar view_time_entries view_news comment_news view_documents view_wiki_pages view_wiki_edits view_messages add_messages view_files browse_repository view_changesets'.split()))
_ANONYMOUS_DEFAULT=tuple(sorted('view_issues view_gantt view_calendar view_time_entries view_news view_documents view_wiki_pages view_wiki_edits view_messages view_files browse_repository view_changesets'.split()))
_GLOBAL_REMOVE=tuple(sorted(('add_issues','add_issue_notes','add_messages')))
_NONMEMBER_STRICT=tuple(x for x in _NONMEMBER_DEFAULT if x not in _GLOBAL_REMOVE)

def global_acl_projection(stdout):
    require(type(stdout) is str and len(stdout)<2*1024*1024,'global_acl_output_bound')
    observed=[strict_json(line.removeprefix('A32_GLOBAL_ACL ')) for line in stdout.splitlines() if line.startswith('A32_GLOBAL_ACL ')]
    require(len(observed)==1 and type(observed[0]) is dict,'global_acl_unique_receipt')
    v=observed[0];keys={'nonmember_before','removed','mapped_intersection','nonmember_after','anonymous_before','anonymous_after','actor_global_permissions'}
    require(set(v)==keys,'global_acl_schema')
    expected={'nonmember_before':_NONMEMBER_DEFAULT,'removed':_GLOBAL_REMOVE,'mapped_intersection':_GLOBAL_REMOVE,'nonmember_after':_NONMEMBER_STRICT,'anonymous_before':_ANONYMOUS_DEFAULT,'anonymous_after':_ANONYMOUS_DEFAULT}
    for k,names in expected.items():require(type(v[k]) is list and v[k]==list(names),'global_acl_exact_permission_set')
    actors=v['actor_global_permissions'];require(type(actors) is dict and set(actors)=={'writer','viewer'},'global_acl_actor_schema')
    for actor,checks in actors.items():
        require(type(checks) is dict and set(checks)=={'issues_create','attachments_upload','add_issues'} and all(x is (actor=='writer') for x in checks.values()),'global_acl_actor_capabilities')
    return {**v,'disposable_fixture_only':True,'raw_seed_stream_retained':False}

_BUILTIN_SQL="SELECT COALESCE(json_agg(json_build_object('builtin',builtin,'permissions_yaml',permissions) ORDER BY builtin),'[]'::json) FROM roles WHERE builtin IN (1,2)"

def builtin_acl_projection(rows):
    require(type(rows) is list and len(rows)==2,'global_acl_sql_rows')
    expected={1:_NONMEMBER_STRICT,2:_ANONYMOUS_DEFAULT};actual={}
    for r in rows:
        require(type(r) is dict and set(r)=={'builtin','permissions_yaml'} and type(r['builtin']) is int and r['builtin'] in expected and r['builtin'] not in actual,'global_acl_sql_identity')
        yaml=r['permissions_yaml'];require(type(yaml) is str and len(yaml)<=1024,'global_acl_sql_yaml')
        lines=yaml.splitlines();require(lines and lines[0]=='---' and all(re.fullmatch(r'- :[a-z0-9_]+',ln) is not None for ln in lines[1:]),'global_acl_sql_yaml')
        perms=sorted(ln[3:] for ln in lines[1:]);require(perms==list(expected[r['builtin']]),'global_acl_sql_exact_permissions')
        actual[r['builtin']]=perms
    return {'nonmember':actual[1],'anonymous':actual[2],'raw_sql_rows_retained':False,'exact_builtin_permissions':True}

def http_shape(response):
    # The original response oracle still decides exact status/version/body.
    # Do not retain MIME parameters, body bytes, header values or user data.
    ct=[v for k,v in response.headers if k.lower()=='content-type']
    allowed={'application/json','application/octet-stream','text/html','text/plain','application/xml','text/xml'}
    media=ct[0].split(';',1)[0].strip().lower() if len(ct)==1 else None
    category=('absent' if not ct else 'multiple' if len(ct)>1 else media if media in allowed else 'other')
    return {'version':response.version if type(response.version) is int and 0<=response.version<=99 else None,'body_bytes':len(response.body),'body_empty':not response.body,'content_type_category':category,'location_present':any(k.lower()=='location' for k,_ in response.headers),'content_disposition_present':any(k.lower()=='content-disposition' for k,_ in response.headers)}

# Fixed privacy-safe log parser diagnostics, not acceptance normalization.
# Every original target still traverses the identical strict parser and RID
# reconciliation (including prefix/unmatched rows). No raw target/log/RID/URL,
# values, error message or traceback content is stored.
_LOG_SOURCES={'app_delta','app_prefix','expected_target','gateway_delta','correlation','standalone'}
_LOG_LOCATIONS={'normalized_target.urlsplit','normalized_target.parse_qsl','correlate_epoch.gateway_json','correlate_epoch.expected_path_urlsplit','correlate_epoch.unclassified'}
_LOG_RID_RELATIONS={'planned_dynamic','planned_static','planned_static_without_rid','prefix_planned_dynamic','prefix_planned_static','prefix_unmatched','unmatched','unknown'}
_LOG_PATH_CATEGORIES={'root','login','logout','my_account','my_page','healthz','up','static','issue','issue_list','attachment','upload','other_relative','unknown'}
_LOG_METHODS={'GET','HEAD','POST','PUT','other','unknown'}
_LOG_COUNT_BUCKETS={'zero','one','two_to_eight','over_eight','unknown'}
_LOG_LENGTH_BUCKETS={'empty','up_to_128','up_to_8192','over_8192','unknown'}
_LOG_FORMATS={'origin_form','other','unknown'}
_LOG_EXCEPTION_CLASSES={'ValueError','UnicodeDecodeError','UnicodeEncodeError','UnicodeError','JSONDecodeError','ContractError','OtherValueError'}
_LOG_GATES={'log_target_url_parse','log_target_query_parse','log_gateway_json_parse','log_expected_url_parse','log_correlation_value_error','log_target','static_query','ambiguous_log','log_rid','log_streams','log_rotation','log_partial','gateway_log','gateway_rid','duplicate_expected_rid','gateway_new_access_set','unexpected_app_new_request','health_boundary','app_log_mismatch','missing_app_log','static_partial','gateway_log_mismatch','duplicate_json','nonfinite_json'}
_LOG_SHAPE_FLAGS=('query_present','bare_field_present','empty_field_present','empty_key_present','empty_value_present','percent_present','invalid_percent_escape_present','semicolon_present')

def _log_path_category(path):
    if type(path) is not str:return 'unknown'
    fixed={'/':'root','/login':'login','/logout':'logout','/my/account':'my_account','/my/page':'my_page','/healthz':'healthz','/up':'up','/issues.json':'issue_list','/uploads.json':'upload'}
    if path in fixed:return fixed[path]
    if path=='/favicon.ico' or path.startswith(('/assets/','/themes/','/plugin_assets/','/images/','/javascripts/','/stylesheets/')):return 'static'
    if path.startswith('/issues/'):return 'issue'
    if path.startswith('/attachments/'):return 'attachment'
    if path.startswith('/') and not path.startswith('//'):return 'other_relative'
    return 'unknown'

def _log_query_shape(t,u=None):
    shape={'target_form':'unknown','path_category':'unknown','query_length_bucket':'unknown','field_count_bucket':'unknown',**{k:None for k in _LOG_SHAPE_FLAGS}}
    if type(t) is not str:return shape
    shape['target_form']='origin_form' if t.startswith('/') and not t.startswith('//') else 'other'
    if u is not None:path,q=u.path,u.query
    else:
        path,sep,q=t.partition('?')
        if not sep:q=''
    shape['path_category']=_log_path_category(path)
    shape['query_present']=bool(q) or '?' in t
    shape['query_length_bucket']='empty' if not q else 'up_to_128' if len(q)<=128 else 'up_to_8192' if len(q)<=8192 else 'over_8192'
    if len(q)>8192:return shape # Diagnostic budget only; original parser unchanged.
    fields=q.split('&') if q else []
    shape['field_count_bucket']='zero' if not fields else 'one' if len(fields)==1 else 'two_to_eight' if len(fields)<=8 else 'over_eight'
    shape['bare_field_present']=any(f!='' and '=' not in f for f in fields)
    shape['empty_field_present']=any(f=='' for f in fields)
    shape['empty_key_present']=any(f.startswith('=') for f in fields)
    shape['empty_value_present']=any('=' in f and f.split('=',1)[1]=='' for f in fields)
    shape['percent_present']='%' in q;shape['invalid_percent_escape_present']=bool(re.search(r'%(?![0-9A-Fa-f]{2})',q));shape['semicolon_present']=';' in q
    return shape

def _log_rid_relation(source,rid_relation):
    return rid_relation if type(rid_relation) is str and rid_relation in _LOG_RID_RELATIONS else 'unknown'

def _log_exception_class(exc):
    n=type(exc).__name__
    return n if n in _LOG_EXCEPTION_CLASSES else 'OtherValueError'

def _log_error(code,location,source,exc,t=None,u=None,method=None,rid_relation='unknown',line_index=None):
    safe={'schema':'a32-log-correlation-diagnostic-v1','fixed_gate':code if code in _LOG_GATES else 'log_correlation_value_error','source_line_identifier':location if location in _LOG_LOCATIONS else 'correlate_epoch.unclassified','source':source if source in _LOG_SOURCES else 'correlation','exception_class':_log_exception_class(exc),'rid_relation':_log_rid_relation(source,rid_relation),'method_category':method if type(method) is str and method in _LOG_METHODS else 'unknown' if method is None else 'other','log_line_index':line_index if type(line_index) is int and 1<=line_index<=100000000 else None,'shape':_log_query_shape(t,u),'raw_values_retained':False,'raw_logs_retained':False,'raw_rid_retained':False,'exception_message_retained':False}
    e=ContractError(safe['fixed_gate']);e._a32_safe_log_diagnostic=safe;return e

def _safe_log_diagnostic(exc):
    d=getattr(exc,'_a32_safe_log_diagnostic',None)
    # Only the sealed factory's fixed schema/enums may survive. In particular
    # an arbitrary attached key or value is never serialized.
    def enum(x,allowed):return type(x) is str and x in allowed
    if type(d) is dict:
        keys={'schema','fixed_gate','source_line_identifier','source','exception_class','rid_relation','method_category','log_line_index','shape','raw_values_retained','raw_logs_retained','raw_rid_retained','exception_message_retained'}
        if set(d)==keys and d['schema']=='a32-log-correlation-diagnostic-v1' and enum(d['fixed_gate'],_LOG_GATES) and enum(d['source_line_identifier'],_LOG_LOCATIONS) and enum(d['source'],_LOG_SOURCES) and enum(d['exception_class'],_LOG_EXCEPTION_CLASSES) and enum(d['rid_relation'],_LOG_RID_RELATIONS) and enum(d['method_category'],_LOG_METHODS) and (d['log_line_index'] is None or type(d['log_line_index']) is int and 1<=d['log_line_index']<=100000000) and all(d[k] is False for k in ('raw_values_retained','raw_logs_retained','raw_rid_retained','exception_message_retained')):
            q=d['shape'];qkeys={'target_form','path_category','query_length_bucket','field_count_bucket',*_LOG_SHAPE_FLAGS}
            if type(q) is dict and set(q)==qkeys and enum(q['target_form'],_LOG_FORMATS) and enum(q['path_category'],_LOG_PATH_CATEGORIES) and enum(q['query_length_bucket'],_LOG_LENGTH_BUCKETS) and enum(q['field_count_bucket'],_LOG_COUNT_BUCKETS) and all(q[k] is None or type(q[k]) is bool for k in _LOG_SHAPE_FLAGS):return d
    code=exc.args[0] if type(exc) is ContractError and len(exc.args)==1 and type(exc.args[0]) is str and exc.args[0] in _LOG_GATES else 'log_correlation_value_error'
    return _log_error(code,'correlate_epoch.unclassified','correlation',exc)._a32_safe_log_diagnostic

def _planned_log_rid_relation(source,rid,planned):
    # Classification ONLY for diagnostics. Never suppress or exempt any line.
    if rid not in planned:return 'prefix_unmatched' if source=='app_prefix' else 'unmatched'
    return ('prefix_planned_' if source=='app_prefix' else 'planned_')+('static' if planned[rid] else 'dynamic')

def normalized_target(t,source='standalone',method=None,rid_relation='unknown',line_index=None):
    try:u=urlsplit(t)
    except ValueError as exc:raise _log_error('log_target_url_parse','normalized_target.urlsplit',source,exc,t,None,method,rid_relation,line_index) from None
    require(not u.scheme and not u.netloc and not u.fragment and u.path.startswith('/') and not u.path.startswith('//'),'log_target')
    # Rails may represent escaped query values with equivalent percent spelling.
    static=u.path=='/favicon.ico' or u.path.startswith(('/assets/','/themes/','/plugin_assets/','/images/','/javascripts/','/stylesheets/'))
    if static and u.query:
        require(re.fullmatch(r'(?:v=)?[A-Za-z0-9._-]{1,128}',u.query) is not None,'static_query')
        return u.path,('static_version',)
    # CPython 3.10.12 strict parse_qsl rejects the empty query; zero fields
    # is the strict-equivalent projection after the original origin/path gate.
    if u.query == '':return u.path,()
    try:return u.path,tuple(parse_qsl(u.query,keep_blank_values=True,strict_parsing=True,encoding='utf-8',errors='strict',max_num_fields=8))
    except ValueError as exc:raise _log_error('log_target_query_parse','normalized_target.parse_qsl',source,exc,t,u,method,rid_relation,line_index) from None
def log_access(app,source='standalone',planned=None):
    starts={};ends={}
    relation=planned if planned is not None else {}
    for line_index,line in enumerate(app.splitlines(),1):
        ms=re.search(r'\bStarted ([A-Z]+) "([^"\r\n]+)"',line)
        me=re.search(r'\bCompleted ([0-9]{3}) ',line)
        if not(ms or me):continue
        require(not(ms and me),'ambiguous_log')
        match=ms or me; tags=re.findall(r'\[([A-Za-z0-9._-]{1,128})\]',line[:match.start()])
        require(bool(tags),'log_rid')
        rid=tags[-1]
        if ms:starts.setdefault(rid,[]).append((ms[1],normalized_target(ms[2],source,ms[1],_planned_log_rid_relation(source,rid,relation),line_index)))
        else:ends.setdefault(rid,[]).append(int(me[1]))
    return starts,ends
def correlate_epoch(events,before,after,authority):
    require(set(before)==set(after)=={'app_stdout','app_stderr','gateway_stdout','gateway_stderr'},'log_streams')
    suffix={}
    for k in before:
        a,b=before[k],after[k];require((not a or a.endswith('\n')) and b.startswith(a),'log_rotation')
        s=b[len(a):];require(not s or s.endswith('\n'),'log_partial');suffix[k]=s
    # Same exact expected set still checked below; this map is diagnostic only.
    planned={e['rid']:bool(e.get('static',False)) for e in events if e['rid'] is not None}
    starts,ends=log_access(suffix['app_stdout']+suffix['app_stderr'],'app_delta',planned)
    olds,olde=log_access(before['app_stdout']+before['app_stderr'],'app_prefix',planned)
    gateway={}
    for line_index,line in enumerate((suffix['gateway_stdout']+suffix['gateway_stderr']).splitlines(),1):
        if '"request_id"' not in line:continue
        require('{' in line,'gateway_log')
        try:row=strict_json(line[line.index('{'):])
        except ContractError:raise
        except ValueError as exc:raise _log_error('log_gateway_json_parse','correlate_epoch.gateway_json','gateway_delta',exc,line_index=line_index) from None
        rid=row.get('request_id')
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
            e=expected[rid];target=normalized_target(e['target'],'expected_target',e['method'],_planned_log_rid_relation('expected_target',rid,planned))
            if e.get('static_query_unarchived'):target=(target[0],('static_version',))
            require(not os_ and not oe and st==[(e['method'],target)] and en==[e['status']],'app_log_mismatch')
    for e in events:
        rid=e['rid'];static=e.get('static',False)
        if not static:require(rid in starts and rid in ends,'missing_app_log')
        else:require((rid not in starts and rid not in ends) or (rid in starts and rid in ends),'static_partial')
        try:path=urlsplit(e['target']).path
        except ValueError as exc:raise _log_error('log_expected_url_parse','correlate_epoch.expected_path_urlsplit','expected_target',exc,e['target'],None,e['method'],'planned_static_without_rid' if rid is None and static else _planned_log_rid_relation('expected_target',rid,planned)) from None
        row={'rid':rid,'method':e['method'],'path':path,'status':e['status'],'mode':e['mode'],'static':static,'app_correlated':rid in starts}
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
        try:
            self.b,phases=parse_seed(seed.stdout,seed.returncode,r.marker)
            global_acl=global_acl_projection(seed.stdout)
        except Exception:
            self.private_write(r.result,'seed-diagnostics.json',seed_failure_projection(seed.stdout,seed.returncode))
            raise
        self.private_write(r.result,'seed-diagnostics.json',{'rc':0,'success':True,'phases':phases,'raw_streams_retained':False})
        self.acl_seed()
        global_acl['independent_sql']=builtin_acl_projection(self.sql(_BUILTIN_SQL,'a32-global-acl-seed'))
        self.private_write(r.result,'seed-global-acl.json',global_acl)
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

    def seed_timestamp_format(self,raw):
        # One small independent read-only metadata query, in the same owned DB
        # as the original seed snapshot. No timestamp values, raw SQL result,
        # user data or exception strings enter the safe diagnostic.
        q="""SELECT json_build_object('declared_type',(SELECT data_type FROM information_schema.columns WHERE table_schema='public' AND table_name='issues' AND column_name='updated_on'),'runtime_type',(SELECT pg_typeof(updated_on)::text FROM issues ORDER BY id LIMIT 1),'datetime_precision',(SELECT datetime_precision FROM information_schema.columns WHERE table_schema='public' AND table_name='issues' AND column_name='updated_on'),'row_count',(SELECT count(*) FROM issues),'null_count',(SELECT count(*) FROM issues WHERE updated_on IS NULL),'session_timezone',current_setting('TimeZone'))"""
        receipt={'schema':'a32-seed-timestamp-format-v1','controller_python':{'implementation':sys.implementation.name if sys.implementation.name in ('cpython','pypy') else 'other','version':list(sys.version_info[:3])},'raw_shape':issue_timestamp_shape_summary(raw),'storage_probe_state':'pending','storage':None,'raw_rows_retained':False}
        try:meta=self.sql(q,'a32-seed-timestamp-storage-type')
        except Exception as exc:
            receipt['storage_probe_state']='failed';receipt['storage_probe_error_class']=type(exc).__name__ if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,80}',type(exc).__name__) else 'OtherError'
            self.private_write(self.r.result,'seed-timestamp-format.json',receipt);raise
        storage=timestamp_storage_projection(meta);receipt.update(storage_probe_state='complete',storage=storage)
        self.private_write(self.r.result,'seed-timestamp-format.json',receipt)
        require(storage['schema_native_without_timezone_verified'],'issue_timestamp_storage_type')
        require(storage['seed_rows_nonnull_verified'],'issue_updated_on_format')

    def snapshot(self,label):
        b=self.b;require(b is not None,'no_bindings')
        q=snapshot_sql(b)
        require(q.startswith('BEGIN TRANSACTION READ ONLY;\n') and q.endswith(';\nCOMMIT;'),'snapshot_transaction')
        raw=self.sql(q.removeprefix('BEGIN TRANSACTION READ ONLY;\n').removesuffix(';\nCOMMIT;'),'a32-snapshot-'+label)
        if label=='seed':self.seed_timestamp_format(raw)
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
        self.private_write(self.r.result,'http-'+label+'.json',{'rid':ids[0],'mode':mode,'method':method,'path':urlsplit(target).path,'status':r.status,'actual_peer':True,'actual_framing_complete':True,'raw_retained':False,**http_shape(r)})
        after=self.snapshot(label+'-after')[0]
        got=verify(r,before,after)
        receipt=got[1] if isinstance(got,tuple) else got
        self.private_write(self.r.result,'case-'+label+'.json',receipt)
        return got

    def correlate_logs(self,label,events,before,after):
        require(re.fullmatch(r'(?:browser-(?:direct|proxy)-(?:writer|viewer)|api-(?:direct|proxy)(?:-partial)?)',label) is not None,'log_diagnostic_scope')
        try:return correlate_epoch(events,before,after,self.r.creds['authority'])
        except ValueError as exc:
            diagnostic=_safe_log_diagnostic(exc)
            self.private_write(self.r.result,'log-correlation-failure-'+label+'.json',{'phase':label,**diagnostic})
            if type(exc) is ContractError:raise
            raise ContractError('log_correlation_value_error') from None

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
                        self.private_write(self.r.result,'logs-'+mode+'-api-partial.json',self.correlate_logs('api-'+mode+'-partial',self.safe[start:],logs,log_end))
                    except Exception:
                        self.private_write(self.r.result,'logs-'+mode+'-api-failed.json',{'complete':False,'raw_retained':False})
                raise
            else:
                log_end=self.r.phase_logs('a32-'+mode+'-api-after')
                self.private_write(self.r.result,'logs-'+mode+'-api.json',self.correlate_logs('api-'+mode,self.safe[start:],logs,log_end))
        final=self.snapshot('final')[0]; summary=oracle.finalize(final)
        self.private_write(self.r.result,'final-global-acl.json',builtin_acl_projection(self.sql(_BUILTIN_SQL,'a32-global-acl-final')))
        require(summary['api_case_counts']=={m:{'attempts':35,'success':21,'expected_denial':14} for m in MODES},'exact_case_totals')
        self.private_write(self.r.result,'api-gates.json',{'all_70_actual_transport_sql_file_gate_pass':True,'oracle_summary':summary,'full_a3_2_pending_external_launcher':True})
        return summary
