"""Pure candidate tests: all business and browser data are synthetic. NO network."""
import ast,base64,copy,hashlib,json,re,sys,time,types,unittest
from pathlib import Path
from urllib.parse import urlencode
HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE/'contract'));sys.path.insert(0,str(HERE/'reference'))
from test_a32 import B,MARKER,initial
from a32_fixture import attachment_spec,attachment_bytes,require,ContractError,MODES
from a32_oracle import build_cases,canonical,Oracle
from a32_browser_contract import SEQUENCE
from a32_transport import generate
from a32_live import parse_seed,seed_failure_projection,SEED_PHASES,correlate_epoch,normalized_target
from a32_browser_host import bind_dict,expected_dynamic,validate
from a32_browser_probe import query_kind,Guard

def worker():
    m=types.ModuleType('a32_generated_test_transport');raw=generate(HERE/'reference/transport_worker_v10.py')
    exec(compile(raw,'<generated-test-worker>','exec'),m.__dict__)
    return m
EP={'direct':{'ip':'172.21.0.2','port':3000},'proxy':{'ip':'172.21.0.3','port':8080}}
AUTH=MARKER+'.test:3000';ORIGIN='http://'+AUTH
def request(mode,actor,method,target,body=None,ct=None):
    h={'Host':AUTH,'Accept':'application/json','Connection':'close','Accept-Encoding':'identity'}
    if actor!='anonymous':h['Authorization']='Basic '+base64.b64encode((MARKER+'-'+('absent' if actor=='invalid-synthetic' else actor)+':SYNTHETIC').encode()).decode()
    if body is not None:h.update({'Content-Type':ct,'Content-Length':str(len(body))})
    return dict(mode=mode,authority=AUTH,endpoints=copy.deepcopy(EP),subnet='172.21.0.0/24',method=method,target=target,headers=h,body_b64=None if body is None else base64.b64encode(body).decode(),timeout_s=10,not_after_unix_ns=1)
class Tests(unittest.TestCase):
    def test_exact_70_requests_worker_policy(self):
        w=worker();n=0
        for mode in MODES:
            for c in build_cases(B,mode):
                payload=canonical(c.request_json) if c.request_json is not None else c.request_body
                ep,m,t,h,body,timeout=w.connections(request(mode,c.actor,c.method,c.target,payload,c.content_type))
                self.assertEqual((ep,m,t,body),(EP[mode],c.method,c.target,payload));n+=1
            for vis in ('shared','restricted'):
                case=mode+'-'+vis;spec=attachment_spec(B,case);aid=123
                up=Oracle(B,initial()).upload_request(case)
                w.connections(request(mode,'writer','POST',up['target'],up['body'],up['content_type']));n+=1
                body=canonical({'issue':{'uploads':[{'token':'SYNTHETIC','filename':spec['filename'],'content_type':spec['content_type'],'description':spec['description']}]}})
                w.connections(request(mode,'writer','PUT',f"/issues/{spec['target_id']}.json",body,'application/json'));n+=1
                for action in ('writer-metadata','writer-download','viewer-metadata','viewer-download','wrong-filename-denied'):
                    t=f'/attachments/{aid}.json' if action.endswith('-metadata') else '/attachments/download/'+str(aid)+'/'+('wrong-' if action=='wrong-filename-denied' else '')+spec['filename']
                    w.connections(request(mode,'viewer' if action.startswith('viewer-') else 'writer','GET',t));n+=1
        self.assertEqual(n,70)
    def test_strict_chunk_delimiters_and_final_terminator(self):
        import io,http.client
        w=worker()
        class F:
            def __init__(self,data):self.data=data
            def makefile(self,*a,**k):return io.BytesIO(self.data)
        prefix=b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n'
        r=w.StrictResponse(F(prefix+b'3\r\nabc\r\n0\r\n\r\n'));r.begin();self.assertEqual(r.read(10),b'abc')
        for bad in (b'3\r\nabc\r\n0\r\n',b'3\r\nabcXX0\r\n\r\n',b'3\nabc\r\n0\r\n\r\n',b'3\r\nabc\r\n0\r\nContent-Length: 3\r\n\r\n'):
            r=w.StrictResponse(F(prefix+bad));r.begin()
            with self.assertRaises((http.client.HTTPException,ValueError)):r.read(10)
    def test_worker_outside_routes_and_auth_rejected(self):
        w=worker();normal=request('direct','writer','GET','/users/current.json')
        for field,value in [('target','/admin'),('target','https://foreign.invalid/'),('target','/users/current.json?key=secret'),('method','PATCH'),('authority','foreign.invalid:3000'),('timeout_s',16)]:
            v=copy.deepcopy(normal);v[field]=value
            with self.assertRaises((ValueError,TypeError,KeyError)):w.connections(v)
        for k,vv in [('Cookie','secret'),('X-Redmine-API-Key','secret'),('Host','foreign.invalid'),('Authorization','Bearer synthetic')]:
            v=copy.deepcopy(normal);v['headers'][k]=vv
            with self.assertRaises((ValueError,TypeError,KeyError)):w.connections(v)
        x=request('direct','anonymous','GET','/users/current.json')
        with self.assertRaises(ValueError):w.connections(x)
    def test_seed_exact_unique_metadata(self):
        b=bind_dict(B);b['redmine_version']='6.1.7.stable'
        phases='\n'.join('A32_PHASE '+json.dumps({'phase':x,'event':ev}) for x in SEED_PHASES for ev in ('entry','success'))
        stream=phases+'\nA32_SEED '+json.dumps(b)
        actual,_=parse_seed(stream,0,MARKER);self.assertEqual(bind_dict(actual),bind_dict(B))
        for bad,rc in [(stream,1),('A32_SEED '+json.dumps(b),0),(stream+'\nA32_SEED '+json.dumps(b),0),(stream.replace('"6.1.7.stable"','"6.1.7"'),0)]:
            with self.assertRaises((ContractError,TypeError,ValueError)):parse_seed(bad,rc,MARKER)
    def test_safe_seed_failure_phase_projection(self):
        phases=[{'phase':'identity','event':'entry'},{'phase':'identity','event':'success'},{'phase':'key','event':'entry'},{'phase':'key','event':'error'}]
        raw='\n'.join('A32_PHASE '+json.dumps(x) for x in phases)+'\nprivate raw error/secret should never appear'
        safe=seed_failure_projection(raw,1)
        self.assertEqual((safe['classification'],safe['completed_phases'],safe['last_phase']),('controlled_seed_phase_failure',['identity'],'key'))
        self.assertNotIn('private raw',json.dumps(safe))
        self.assertEqual(seed_failure_projection(raw+'\nA32_PHASE {"phase":"fresh","event":"entry"}',1)['classification'],'seed_diagnostics_missing_or_invalid')
        self.assertEqual(seed_failure_projection('arbitrary raw error',1)['classification'],'seed_diagnostics_missing_or_invalid')
    def test_complete_api_log_delta_and_negative(self):
        empty={k:'' for k in ('app_stdout','app_stderr','gateway_stdout','gateway_stderr')}
        e={'rid':'a32-rid-1','mode':'proxy','method':'GET','target':'/issues.json?status_id=%2A','status':200,'static':False}
        row={'request_id':e['rid'],'method':'GET','target':'/issues.json','status':200,'outcome':'complete','upstream':AUTH,'bytes_in':0,'bytes_out':10}
        after=dict(empty,app_stdout='[a32-rid-1] Started GET "/issues.json?status_id=*"\n[a32-rid-1] Completed 200 OK\n',gateway_stdout=json.dumps(row)+'\n')
        self.assertTrue(correlate_epoch([e],empty,after,AUTH)['full_delta'])
        for bad in [dict(after,app_stdout=after['app_stdout'].replace('status_id=*','status_id=1')),dict(after,gateway_stdout=after['gateway_stdout']*2),dict(after,app_stdout=after['app_stdout']+'[other] Started POST "/issues"\n')]:
            with self.assertRaises(ContractError):correlate_epoch([e],empty,bad,AUTH)
    def test_static_query_scope_not_raw(self):
        self.assertEqual(normalized_target('/assets/a.css?abc'),('/assets/a.css',('static_version',)))
        with self.assertRaises(ContractError):normalized_target('/assets/a.css?key=token')
    def test_browser_request_policy_and_csrf(self):
        p={'origin':ORIGIN,'actor':'viewer','issue_paths':['/issues/201','/issues/204']}
        s={'username':MARKER+'-viewer','password':'SYNTHETIC-SECRET-NOT-REAL'}
        g=Guard(p,s);g.tokens['/login']='one'
        req={'method':'POST','url':ORIGIN+'/login','headers':{'Content-Type':'application/x-www-form-urlencoded','Origin':ORIGIN,'Referer':ORIGIN+'/login'},'postData':urlencode({'username':s['username'],'password':s['password'],'authenticity_token':'one','back_url':''})}
        bad=copy.deepcopy(req);bad['postData']=req['postData'].replace('authenticity_token=one','authenticity_token=bad');self.assertFalse(g.permit(bad))
        self.assertTrue(g.permit(req));self.assertFalse(g.permit(req))
        g.tokens['/logout']='two'
        logout={'method':'POST','url':ORIGIN+'/logout','headers':{'Content-Type':'application/x-www-form-urlencoded'},'postData':'authenticity_token=two&commit=Logout'}
        home={'method':'GET','url':ORIGIN+'/login?'+urlencode({'back_url':ORIGIN+'/'}),'headers':{}}
        self.assertFalse(g.permit(home));self.assertTrue(g.permit(logout));self.assertTrue(g.permit(home))
        self.assertFalse(g.permit(dict(home,headers={'Authorization':'Basic forbidden'})))
        self.assertIsNone(query_kind(p,'GET',ORIGIN+'/login?back_url='+'https://foreign.invalid'))
        self.assertIsNone(query_kind(p,'GET',ORIGIN+'/issues/123'))
        self.assertIsNone(query_kind(p,'POST',ORIGIN+'/issues/201'))
    def make_browser(self,mode,actor):
        proof={'expected_ipv4':EP[mode]['ip'],'expected_port':EP[mode]['port'],'origin':ORIGIN}
        dyn=expected_dynamic(B,mode,actor);rows=[]
        for i,(meth,path,q,st) in enumerate(dyn):
            rows.append({'method':meth,'path':path,'query_kind':q,'status':st,'rid':f'rid-{i}','peer_verified':True,'peer_ipv4':proof['expected_ipv4'],'peer_port':proof['expected_port'],'location_same_origin':True if st==302 else None,'static':False})
        # Exact response ordering and chain boundaries, synthetic only.
        chains=[];pending=[]
        for x in rows:
            pending.append(x)
            if x['status']!=302:chains.append(pending);pending=[]
        hops=[]
        for j,c in enumerate(chains):
            for x in c:
                hops.append({'sequence':len(hops)+1,'network_id_digest':hashlib.sha256(str(j).encode()).hexdigest(),'method':x['method'],'path':x['path'],'query_kind':x['query_kind'],'status':x['status'],'response_seen':True,'peer_verified':True,'terminal':'redirect' if x['status']==302 else 'finished'})
        session=[]
        offset=0
        for step,meth,path,st,loc,identity,csrf in SEQUENCE:
            i=next(i for i in range(offset,len(rows)) if (rows[i]['method'],rows[i]['path'],rows[i]['status'],rows[i]['query_kind'])==(meth,path,st,'absent'))
            offset=i+1;x=rows[i]
            session.append({'mode':mode,'actor':actor,'step':step,'method':meth,'path':path,'status':st,'location_path':loc,'location_query_contract':'exact_back_url' if step in ('protected-before','protected-after-logout') else 'absent' if loc is None else 'empty','request_query_absent':True,'identity_verified':identity,'csrf_form_or_submission_verified':csrf,'same_origin':True,'actual_browser_network_verified':True,'no_basic_or_api_key':True,'rid':x['rid']})
        vis=[]
        if actor=='viewer':
            for i,path in enumerate([f"/issues/{B.issues[mode+'-open-a']}",f"/issues/{B.issues[mode+'-hidden']}"]):
                x=next(x for x in rows if x['path']==path)
                vis.append({'mode':mode,'actor':actor,'method':'GET','path':path,'status':x['status'],'request_query_absent':True,'same_origin':True,'actual_browser_network_verified':True,'authenticated_viewer_session_verified':True,'no_basic_or_api_key':True,'expected_visible_fields_match':i==0,'protected_content_absent':True,'rid':x['rid']})
        f={'csrf_matches_dom':True,'origin_header':'exact','referer_header':'exact','host_header':'not_observed'}
        v={'mode':mode,'actor':actor,'browser_version':'151.0.7922.34','session':session,'visibility':vis,'form_proofs':{'/login':f,'/logout':copy.deepcopy(f)},'http_receipts':rows,'network_audit':{'hops':hops,'pending':0,'failed':0,'redirects':sum(x['status']==302 for x in rows)},'browser_closed':True,'external_log_sql_pending':True,'proof_sha256':'a'*64}
        return v,proof
    def test_browser_receipt_independent_crossbinding(self):
        for mode in MODES:
            for actor in ('writer','viewer'):
                v,p=self.make_browser(mode,actor)
                events,rids,s=validate(B,mode,actor,v,p,'a'*64,initial(),initial(),set())
                self.assertEqual(len(events),len(rids));self.assertFalse(s['session']['actual_browser_A3_2_pass'])
                for mut in ('wrong_peer','missing','rid','chain','csrf','extra'):
                    x=copy.deepcopy(v)
                    if mut=='wrong_peer':x['http_receipts'][0]['peer_ipv4']='172.21.0.9'
                    if mut=='missing':x['http_receipts'].pop()
                    if mut=='rid':x['session'][2]['rid']='unknown'
                    if mut=='chain':x['network_audit']['hops'][1]['network_id_digest']='b'*64
                    if mut=='csrf':x['form_proofs']['/logout']['csrf_matches_dom']=False
                    if mut=='extra':x['http_receipts'][0]['raw']='private'
                    with self.assertRaises((ContractError,KeyError)):validate(B,mode,actor,x,p,'a'*64,initial(),initial(),set())
                with self.assertRaises(ContractError):validate(B,mode,actor,v,p,'a'*64,initial(),initial(),{v['http_receipts'][0]['rid']})

# Generic compatibility/fixture regressions. All data below are synthetic;
# these tests exercise the reusable source directly, without private proofs.
from types import SimpleNamespace
from unittest.mock import Mock,patch
from urllib.parse import parse_qsl
import a32_oracle as o
import a32_live as live
import test_a32 as f
base='2026-01-02T03:04:05'

class TimestampTests(unittest.TestCase):
 def test_all_native_precision_widths_lossless(self):
    for digits in ('','1','12','123','1234','12345','123456','000001','00001','0'):
        value=base+('.'+digits if digits else '')
        parsed=o.parse_issue_updated_on(value)
        self.assertEqual((parsed.year,parsed.month,parsed.day,parsed.hour,parsed.minute,parsed.second),(2026,1,2,3,4,5))
        self.assertEqual(parsed.microsecond,int(digits.ljust(6,'0')) if digits else 0);self.assertIsNone(parsed.tzinfo)
    self.assertLess(o.parse_issue_updated_on(base+'.1234'),o.parse_issue_updated_on(base+'.12345'))
    self.assertEqual(o.parse_issue_updated_on(base+'.1234'),o.parse_issue_updated_on(base+'.123400'))
 def test_invalid_full_naive_schema(self):
    vals=(None,1,True,1.5,b'2026-01-01T00:00:00',[],{},'2026-01-02',base[:-3],base.replace('T',' '),base+'Z',base+'+00:00',base+'-01:30',base+'.1234567',base+'.',base+',5',base+'\n',' '+base,base+' ','2026-02-29T00:00:00','2026-13-01T00:00:00','2026-01-02T24:00:00','2026-01-02T00:00:60','0000-01-01T00:00:00','infinity','２０２６-01-02T00:00:00')
    for value in vals:
        with self.subTest(value=value),self.assertRaisesRegex(f.ContractError,'issue_updated_on_format'):o.parse_issue_updated_on(value)
 def test_normalize_preserves_raw_hash_and_non_target_rows(self):
    a=f.initial();a['issues'][0]['updated_on']=base+'.1234';b=copy.deepcopy(a);b['issues'][0]['updated_on']=base+'.123400'
    x=o.normalize_snapshot(a);y=o.normalize_snapshot(b)
    self.assertEqual(x['issues'][0]['updated_on'],base+'.1234');self.assertEqual(y['issues'][0]['updated_on'],base+'.123400');self.assertNotEqual(o.canonical(x),o.canonical(y));self.assertNotEqual(hashlib.sha256(o.canonical(x)).hexdigest(),hashlib.sha256(o.canonical(y)).hexdigest())
    self.assertEqual(x['issues'][1:],y['issues'][1:])
    for bad in (None,base+'Z','2026-01-02T24:00:00'):
        z=copy.deepcopy(a);z['issues'][0]['updated_on']=bad
        with self.assertRaisesRegex(f.ContractError,'issue_updated_on_format'):o.normalize_snapshot(z)
 def test_actual_attach_comparison_rejects_regression_and_non_target_change(self):
    seed=f.initial()
    for row in seed['issues']:row['updated_on']=base+'.12345'
    oracle=o.Oracle(f.B,seed);rids=(f'id-{n}' for n in range(1,100));f.advance_static(oracle,'direct',rids)
    handle=f.uploaded(oracle,'direct-shared',1,next(rids));response,before,after=f.attach_values(oracle,handle,next(rids))
    target_id=f.attachment_spec(f.B,handle.case)['target_id'];target=next(x for x in after['issues'] if x['id']==target_id)
    pos=oracle.position;target['updated_on']=base+'.1234'
    with self.assertRaisesRegex(f.ContractError,'attach_target_clock_or_version_regressed'):oracle.verify_attach(handle,response,before,after)
    self.assertEqual(oracle.position,pos)
    target['updated_on']=base+'.123451';bad=copy.deepcopy(after);next(x for x in bad['issues'] if x['id']!=target_id)['updated_on']=base+'.123450'
    with self.assertRaisesRegex(f.ContractError,'after_sql_mismatch'):oracle.verify_attach(handle,response,before,bad)
    self.assertEqual(oracle.position,pos)
    oracle.verify_attach(handle,response,before,after);self.assertEqual(next(x for x in oracle.expected['issues'] if x['id']==target_id)['updated_on'],base+'.123451')
 def test_safe_shape_summary_no_raw_values(self):
    values=[base,base+'.1',base+'.12',base+'.123',base+'.1234',base+'.12345',base+'.123456',base+'.1234567',base+'Z',base+'+01:00',base.replace('T',' '),None,{'secret_fixture':'NO_RAW'},999]
    raw={'issues':[{'id':'DO_NOT_RETAIN_ID','updated_on':x,'subject':'NO_RAW_SUBJECT'} for x in values]}
    q=o.issue_timestamp_shape_summary(raw);self.assertEqual(q['rows_examined'],len(values));self.assertEqual(q['compat_parser_counts'],{'pass':7,'reject':7});self.assertEqual(q['fraction_width_counts']['over6'],1);self.assertEqual(q['suffix_counts']['Z'],1);self.assertEqual(q['suffix_counts']['numeric_offset'],1);self.assertFalse(q['raw_values_retained'])
    encoded=json.dumps(q);self.assertNotIn(base,encoded);self.assertNotIn('DO_NOT_RETAIN_ID',encoded);self.assertNotIn('NO_RAW',encoded)
 def test_seed_storage_receipt_written_before_failure(self):
    valid={'declared_type':'timestamp without time zone','runtime_type':'timestamp without time zone','datetime_precision':6,'row_count':8,'null_count':0,'session_timezone':'Etc/UTC'}
    writes=[];obj=live.Business.__new__(live.Business);obj.r=SimpleNamespace(result=Path('/synthetic-not-used'));obj.private_write=lambda root,name,value:writes.append((name,value));obj.sql=Mock(return_value=valid)
    raw=f.initial();raw['issues'][0]['updated_on']=base+'.12345';obj.seed_timestamp_format(raw)
    self.assertEqual(len(writes),1);self.assertEqual(writes[-1][0],'seed-timestamp-format.json');d=writes[-1][1];self.assertEqual(d['controller_python']['version'],list(sys.version_info[:3]));self.assertTrue(d['storage']['schema_native_without_timezone_verified']);self.assertTrue(d['storage']['seed_rows_nonnull_verified']);self.assertFalse(d['raw_rows_retained']);self.assertNotIn(base,json.dumps(d))
    query=obj.sql.call_args.args[0];self.assertIn('pg_typeof(updated_on)',query);self.assertIn('information_schema.columns',query);self.assertNotRegex(query,r'\b(INSERT|UPDATE|DELETE|ALTER|DROP)\b')
    for key,value,gate in [('runtime_type','timestamp with time zone','issue_timestamp_storage_type'),('declared_type','text','issue_timestamp_storage_type'),('datetime_precision',7,'issue_timestamp_storage_type'),('null_count',1,'issue_updated_on_format')]:
        bad=copy.deepcopy(valid);bad[key]=value;obj.sql=Mock(return_value=bad)
        with self.assertRaisesRegex(f.ContractError,gate):obj.seed_timestamp_format(raw)
        self.assertEqual(writes[-1][1]['storage_probe_state'],'complete');self.assertNotIn(base,json.dumps(writes[-1][1]))
    obj.sql=Mock(side_effect=RuntimeError('NO_RAW_EXCEPTION'))
    with self.assertRaises(RuntimeError):obj.seed_timestamp_format(raw)
    self.assertEqual(writes[-1][1]['storage_probe_state'],'failed');self.assertNotIn('NO_RAW_EXCEPTION',json.dumps(writes[-1][1]))
 def test_snapshot_diagnostic_precedes_normalization_and_only_seed(self):
    calls=[];obj=live.Business.__new__(live.Business);obj.b=f.B;obj.sql=Mock(return_value=f.initial());obj.seed_timestamp_format=lambda raw:calls.append('timestamp')
    with patch.object(live,'normalize_snapshot',side_effect=lambda raw:(_ for _ in ()).throw(f.ContractError('issue_updated_on_format'))):
        with self.assertRaisesRegex(f.ContractError,'issue_updated_on_format'):obj.snapshot('seed')
        self.assertEqual(calls,['timestamp'])
        with self.assertRaisesRegex(f.ContractError,'issue_updated_on_format'):obj.snapshot('phase-later')
        self.assertEqual(calls,['timestamp'])

# Independent expected exact official loader list, not copied from the tested helpers.
BEFORE=sorted(['view_issues','add_issues','add_issue_notes','save_queries','view_gantt','view_calendar','view_time_entries','view_news','comment_news','view_documents','view_wiki_pages','view_wiki_edits','view_messages','add_messages','view_files','browse_repository','view_changesets'])
ANON=sorted(['view_issues','view_gantt','view_calendar','view_time_entries','view_news','view_documents','view_wiki_pages','view_wiki_edits','view_messages','view_files','browse_repository','view_changesets'])
REMOVED=sorted(['add_issues','add_issue_notes','add_messages']);AFTER=sorted(set(BEFORE)-set(REMOVED))
def acl():return {'nonmember_before':BEFORE[:],'removed':REMOVED[:],'mapped_intersection':REMOVED[:],'nonmember_after':AFTER[:],'anonymous_before':ANON[:],'anonymous_after':ANON[:],'actor_global_permissions':{role:{k:role=='writer' for k in ('issues_create','attachments_upload','add_issues')} for role in ('writer','viewer')}}
def stream(a):return 'A32_GLOBAL_ACL '+json.dumps(a)+'\n'
def yaml(values):return '---\n'+''.join('- :'+x+'\n' for x in values)
def rows():return [{'builtin':1,'permissions_yaml':yaml(AFTER)},{'builtin':2,'permissions_yaml':yaml(ANON)}]

class ViewerFixtureTests(unittest.TestCase):
 def test_exact_17_to_14_and_actor_controller_proof(self):
    p=live.global_acl_projection(stream(acl()))
    self.assertEqual(len(p['nonmember_before']),17);self.assertEqual(len(p['nonmember_after']),14);self.assertEqual(p['removed'],REMOVED);self.assertEqual(p['anonymous_before'],p['anonymous_after']);self.assertTrue(p['disposable_fixture_only']);self.assertFalse(p['raw_seed_stream_retained'])
    self.assertTrue(all(p['actor_global_permissions']['writer'].values()));self.assertFalse(any(p['actor_global_permissions']['viewer'].values()))
 def test_bad_receipts_fail_closed(self):
    for key,value in [('removed',REMOVED+['edit_wiki_pages']),('nonmember_before',BEFORE+['edit_own_messages']),('nonmember_after',AFTER+['add_issues']),('anonymous_after',ANON[:-1]),('mapped_intersection',REMOVED[:-1])]:
        d=acl();d[key]=value
        with self.subTest(key=key),self.assertRaises(ContractError):live.global_acl_projection(stream(d))
    for actor,key,value in [('viewer','issues_create',True),('viewer','attachments_upload',True),('writer','add_issues',False),('viewer','add_issues',0),('writer','issues_create',1)]:
        d=acl();d['actor_global_permissions'][actor][key]=value
        with self.subTest(actor=actor,key=key),self.assertRaises(ContractError):live.global_acl_projection(stream(d))
    for s in ('',stream(acl())+stream(acl()),stream({**acl(),'unknown':'NEVER_SAVE_RAW'})):
        with self.assertRaises(ContractError):live.global_acl_projection(s)
 def test_independent_sql_exact_shape_and_permissions(self):
    p=live.builtin_acl_projection(rows());self.assertEqual(p,{'nonmember':AFTER,'anonymous':ANON,'raw_sql_rows_retained':False,'exact_builtin_permissions':True})
    self.assertEqual(live.builtin_acl_projection([{'builtin':2,'permissions_yaml':yaml(reversed(ANON))},{'builtin':1,'permissions_yaml':yaml(reversed(AFTER))}]),p)
    self.assertIn('FROM roles WHERE builtin IN (1,2)',live._BUILTIN_SQL);self.assertNotRegex(live._BUILTIN_SQL,r'\b(INSERT|UPDATE|DELETE|ALTER|DROP)\b')
 def test_sql_wrong_role_or_grant_or_raw_yaml_rejected(self):
    for d in (rows()[:1],rows()+rows(),[rows()[0],rows()[0]],[{'builtin':True,'permissions_yaml':yaml(AFTER)},rows()[1]],[{'builtin':1,'permissions_yaml':yaml(AFTER+['add_issues'])},rows()[1]],[{'builtin':1,'permissions_yaml':yaml(AFTER+[AFTER[0]])},rows()[1]],[rows()[0],{'builtin':2,'permissions_yaml':'---\n!unsafe raw secret'}]):
        with self.assertRaises(ContractError):live.builtin_acl_projection(d)
 def test_safe_http_receipt_shape_no_values(self):
    h=(('Content-Type','application/json; secret=NEVER_SAVE_RAW'),('Location','PRIVATE_REDIRECT'),('Content-Disposition','private filename'),('Set-Cookie','PRIVATE_COOKIE'))
    r=SimpleNamespace(headers=h,version=11,body=b'PRIVATE_BODY')
    self.assertEqual(live.http_shape(r),{'version':11,'body_bytes':12,'body_empty':False,'content_type_category':'application/json','location_present':True,'content_disposition_present':True})
    self.assertNotRegex(json.dumps(live.http_shape(r)),r'PRIVATE|NEVER_SAVE_RAW')
    for headers,category in [((), 'absent'),((('content-type','other/PRIVATE'),),'other'),((('Content-Type','text/html'),('content-type','application/json')),'multiple')]:
        t=live.http_shape(SimpleNamespace(headers=headers,version=10,body=b''));self.assertEqual(t['content_type_category'],category);self.assertTrue(t['body_empty']);self.assertEqual(t['version'],10)

 # This source is usable only inside the original new owned fixture guard.
 def test_seed_only_exact_permission_change(self):
        rb=(HERE/'seed_a32.rb').read_text()
        self.assertEqual(rb.count('non.remove_permission!(*approved_remove)'),1)
        self.assertIn('approved_remove=%i[add_issues add_issue_notes add_messages].sort',rb)
        self.assertIn('Redmine::AccessControl.allowed_actions(permission) & global_actions',rb)
        self.assertIn('u=User.find(users.fetch(actor).id)',rb)
        self.assertLess(rb.index("A32.stage('fresh')"),rb.index('non.remove_permission!'))
        self.assertLess(rb.index('non.remove_permission!'),rb.index("A32.stage('accounts')"))
        src=(HERE/'a32_live.py').read_text()
        self.assertLess(src.index('global_acl_projection(seed.stdout)'),src.index("self.private_write(r.result,'seed-global-acl.json'"))
        self.assertLess(src.index("'final-global-acl.json'"),src.index("'api-gates.json'"))

def legacy_query(query,**kwargs):
    # CPython 3.10.12 rejects the empty input with strict_parsing.
    if query=='' and kwargs.get('strict_parsing'):raise ValueError('synthetic legacy empty query')
    return parse_qsl(query,**kwargs)

class QueryCompatibilityTests(unittest.TestCase):
    def test_queryless_origin_form_but_not_invalid_origin(self):
        with patch.object(live,'parse_qsl',side_effect=legacy_query) as spy:
            for path in ('/healthz','/','/my/account','/up','/login','/logout','/issues/42.json','/assets/x.css','/favicon.ico'):
                self.assertEqual(normalized_target(path),(path,()))
            self.assertEqual(normalized_target('/healthz?'),('/healthz',()))
            for target in ('http://foreign.invalid/healthz','//foreign.invalid/healthz','healthz','/healthz#fragment'):
                with self.assertRaisesRegex(ContractError,'log_target'):normalized_target(target)
            spy.assert_not_called()
    def test_nonempty_still_exact_and_bounded(self):
        query=urlencode({'back_url':ORIGIN+'/my/account'})
        with patch.object(live,'parse_qsl',side_effect=legacy_query) as spy:
            self.assertEqual(normalized_target('/login?'+query),('/login',(('back_url',ORIGIN+'/my/account'),)))
            spy.assert_called_once_with(query,keep_blank_values=True,strict_parsing=True,encoding='utf-8',errors='strict',max_num_fields=8)
        for t in ('/login?bare','/login?a=1&','/login?&a=1','/login?&','/login?back_url=%FF','/login?'+'&'.join('k%d=v'%n for n in range(9))):
            with self.subTest(target=t),self.assertRaisesRegex(ContractError,'log_target_query_parse'):normalized_target(t)
        self.assertEqual(normalized_target('/assets/x.css?v=cache123'),('/assets/x.css',('static_version',)))
        with self.assertRaisesRegex(ContractError,'static_query'):normalized_target('/assets/x.css?unknown=value')
    def test_unmatched_health_row_still_enters_full_rid_epoch(self):
        empty={k:'' for k in ('app_stdout','app_stderr','gateway_stdout','gateway_stderr')}
        def log(target,rid):return f'[{rid}] Started GET "{target}"\n[{rid}] Completed 200 OK\n'
        planned={'rid':'a32-rid-1','mode':'direct','method':'GET','target':'/my/account','status':200,'static':False}
        old=dict(empty,app_stdout='[health-old] Started GET "/healthz"\n')
        new=dict(empty,app_stdout=old['app_stdout']+'[health-old] Completed 200 OK\n'+log('/healthz','health-new')+log('/my/account',planned['rid']))
        with patch.object(live,'parse_qsl',side_effect=legacy_query):
            result=correlate_epoch([planned],old,new,AUTH)
            self.assertEqual(result['health'],{'started':1,'completed':2})
            self.assertTrue(result['full_delta'])
            for t in ('/healthz?x=1','/my/account'):
                bad=dict(new,app_stdout=new['app_stdout']+log(t,'unexpected'))
                with self.assertRaisesRegex(ContractError,'unexpected_app_new_request'):correlate_epoch([planned],old,bad,AUTH)
    def test_failure_diagnostic_is_bounded_and_no_raw(self):
        empty={k:'' for k in ('app_stdout','app_stderr','gateway_stdout','gateway_stderr')}
        value='SYNTH-PRIVATE-VALUE-NOT-RETAINED'
        rid='SYNTH-RID-NOT-RETAINED'
        wanted={'rid':rid,'mode':'direct','method':'GET','target':'/login','status':200,'static':False}
        invalid=f'[{rid}] Started GET "/login?{value}"\n[{rid}] Completed 200 OK\n'
        business=live.Business.__new__(live.Business)
        business.r=SimpleNamespace(result=Path('/synthetic-not-used'),creds={'authority':AUTH})
        output=[]
        business.private_write=lambda root,name,data:output.append((name,data))
        with self.assertRaisesRegex(ContractError,'log_target_query_parse'):
            business.correlate_logs('api-direct',[wanted],empty,dict(empty,app_stdout=invalid))
        name,d=output[0]
        self.assertEqual(name,'log-correlation-failure-api-direct.json')
        self.assertEqual((d['source'],d['rid_relation'],d['fixed_gate']),('app_delta','planned_dynamic','log_target_query_parse'))
        self.assertTrue(d['shape']['bare_field_present'])
        encoded=json.dumps(d)
        for secret in (value,rid,AUTH,invalid):self.assertNotIn(secret,encoded)
        self.assertFalse(d['raw_logs_retained'])
        self.assertFalse(d['raw_rid_retained'])
        self.assertFalse(d['exception_message_retained'])
        # An old prefix is never exempt from strict parsing either.
        with self.assertRaisesRegex(ContractError,'log_target_query_parse') as e:
            correlate_epoch([wanted],dict(empty,app_stdout=invalid),dict(empty,app_stdout=invalid),AUTH)
        self.assertEqual(live._safe_log_diagnostic(e.exception)['source'],'app_prefix')

if __name__=='__main__':unittest.main()
