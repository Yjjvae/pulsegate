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
if __name__=='__main__':unittest.main()
