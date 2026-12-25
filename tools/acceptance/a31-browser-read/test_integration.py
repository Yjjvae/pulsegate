"""Pure in-memory integration boundary and deterministic adapter tests."""
import ast,copy,json,tempfile,unittest
from pathlib import Path
from browser_glue import *
from integrated_runner import BrowserRun,new_envelope,constructor_cleanup,same_envelope,check_budget,host_preflight

M='a31-0123456789abcdef'
G='pulsegate-a31:test'
R=Path('/tmp/a31-test-private')
NET='172.20.0.0/24'
NID='netid'
SEC={'defaultAction':'SCMP_ACT_ERRNO','syscalls':[]}
def make_model(runtime):
    # Reuse actual V10 pure configuration generator; files/credentials synthetic
    # only in TemporaryDirectory, no daemon.
    _,m,_=v10.create_runtime(runtime,M,G)
    m['networks']['lab']['name']=M+'_lab'
    for k,item in m['volumes'].items():item['name']=M+'_'+k
    for name in ('db','gateway','client'):m['services'][name]['networks']={'lab':None}
    for b in m['services'].values():
        vals=[]
        for raw in b.get('volumes',[]):
            source,target,*ro=raw.split(':')
            vals.append({'type':'bind' if source.startswith('/') else 'volume','source':source,'target':target,'read_only':bool(ro)})
        b['volumes']=vals
    m['services']['browser']=service(runtime)
    m['services']['browser']['networks']={'lab':None}
    return m

def fields(runtime=R):
    ep={'NetworkID':NID,'IPAddress':'172.20.0.5','IPPrefixLen':24,'Gateway':'','IPv6Gateway':'','GlobalIPv6Address':''}
    cfg={'bindings':{},'publish_all':False,'user':'pwuser','readonly':True,'tmpfs':{'/tmp':'rw,nosuid,nodev,size=768m,mode=1777'},'capdrop':['ALL'],'capadd':None,'dns':None,
         'security':['no-new-privileges','seccomp='+json.dumps(SEC)],'privileged':False,'devices':None,'ipc':'private','shm':256*1024**2,'memory':2*1024**3,'pids':256,'cpus':2000000000,'init':True,'restart':'no','entrypoint':IDLE[:3],'command':[IDLE[3]],'pid_mode':'','network_mode':M+'_lab','extra_hosts':None,'dns_search':None,'dns_options':None}
    mounts=[{'Type':typ,'Source':src,'Destination':target,'RW':not ro} for typ,src,target,ro in expected_mounts(runtime)]
    return {'network':{M+'_lab':ep},'ports':{},'mounts':mounts,'host':cfg}

def fixture(mode='proxy'):
    endpoint={'ip':'172.20.0.4' if mode=='proxy' else '172.20.0.2','port':8080 if mode=='proxy' else 3000}
    worker={'uid':1000,'gid':1000,'ip':'172.20.0.5','iface':'eth0',**{k:True for k in bc.TRUE_KEYS}}
    seed={'id':7,'project_id':2,'author_id':3,'status_id':1}
    p=proof(M,mode,seed,endpoint,worker,NET,'a'*64)
    def row(method,path,status,i):
        return {'method':method,'path':path,'status':status,'rid':str(mode)+'-rid-'+str(i),'peer_verified':True,
                'peer_ipv4':p['expected_ipv4'],'peer_port':p['expected_port'],'location_same_origin':True if status==302 else None}
    rows=[row('GET','/login',200,1),row('POST','/login',302,2),row('GET','/my/page',200,3),row('GET','/my/account',200,4),
          row('GET','/issues/7',200,5),row('GET','/issues/7',200,6),row('GET','/assets/application-123.css',200,7),row('GET','/issues/7.json',200,8)]
    if mode=='direct':rows[6]['rid']=None
    primary={k:rows[i] for k,i in [('login_get',0),('login_post',1),('account',3),('seed_ui',4),('reload',5),('css',6),('api',7)]}
    hops=[{'sequence':i,'network_id_digest':('%064x'%(2 if i in (2,3) else i)),'method':x['method'],'path':x['path'],'status':x['status'],
           'response_seen':True,'peer_verified':True,'terminal':'redirect' if x['status']==302 else 'finished'} for i,x in enumerate(rows,1)]
    result={'phase':'browser_read_complete_external_gates_pending','browser_checks_pass':True,'a31_full_pass':False,
        'requires_external_log_sql_gate':True,'issue_business_mutations':None,'issue_write_http_allowed':False,'login_submission':{'csrf_matches_dom':True,'origin_header':'exact','referer_header':'exact','host_header':'not_observed'},'mode':mode,'proof_sha256':'c'*64,
        'logical_origin':p['origin'],'primary':primary,'multi_instance':False,'browser_version':bc.CHROME_VERSION,'css':{'length':32313,'sha256':'d'*64,'path':rows[6]['path']},
        'network_audit':{'hops':hops,'pending':0,'failed':0,'redirects':1},'http_receipts':rows,'requestfailed':[],'browser_context_and_browser_closed':True,'rc':0,'elapsed_seconds':1.2}
    return p,result,{'proof_sha256':'c'*64}

class Integration(unittest.TestCase):
    def test_pinned_input_adapter(self):
        verify_source_inputs()
        out=worker_inputs(HERE/'browser_origin')
        self.assertIn(b'/tmp/a31-results-$mode',out['worker-entry.sh'])
        self.assertNotIn(b':/results',out['worker-entry.sh'])
        self.assertIn(b'--require-hashes',out['worker-entry.sh'])
        for name,data in out.items():
            if name.endswith('.py'):ast.parse(data,filename=name,feature_version=(3,10))
        self.assertIn(b'chromium_sandbox=True',out['browser_read_probe.py'])
        self.assertNotIn(b'--no-sandbox',out['browser_read_probe.py'])
    def test_model_rejects_bad_browser(self):
        with tempfile.TemporaryDirectory() as td:
            runtime=Path(td)/'private';m=make_model(runtime)
            self.assertTrue(own_model(m,M,G,runtime))
            for k,val in [('ports',[{'target':8080}]),('network_mode','host'),('cap_add',['SYS_ADMIN']),('ipc','host'),('read_only',False),('user','root'),('security_opt',['seccomp:unconfined']),('mem_limit','5g'),('environment',{'PASSWORD':'synthetic'})]:
                bad=copy.deepcopy(m);bad['services']['browser'][k]=val
                with self.subTest(k=k),self.assertRaises((v10.GateError,ValueError,TypeError)):own_model(bad,M,G,runtime)
    def test_actual_browser_isolation_and_resources(self):
        good=browser_running(R,M,NID,NET,fields(),SEC);self.assertEqual(good['ip'],'172.20.0.5')
        for k,v in [('privileged',True),('capadd',['SYS_ADMIN']),('readonly',False),('user','0'),('security',['no-new-privileges','seccomp:unconfined']),('ipc','host'),('pids',0),('cpus',0),('bindings',{'80/tcp':[]}),('tmpfs',{'/tmp':'rw'})]:
            bad=fields();bad['host'][k]=v
            with self.subTest(k=k),self.assertRaises(Exception):browser_running(R,M,NID,NET,bad,SEC)
        bad=fields();bad['mounts'].append({'Type':'bind','Source':'/var/run/docker.sock','Destination':'/var/run/docker.sock','RW':True})
        with self.assertRaises(v10.GateError):browser_running(R,M,NID,NET,bad,SEC)
        bad=fields();bad['network']['foreign']={}
        with self.assertRaises(v10.GateError):browser_running(R,M,NID,NET,bad,SEC)
        bad=fields();bad['network'][M+'_lab']['Gateway']='172.20.0.1'
        with self.assertRaises(v10.GateError):browser_running(R,M,NID,NET,bad,SEC)
    def test_proof_not_invented(self):
        w={'uid':1000,'gid':1000,'ip':'172.20.0.5','iface':'eth0',**{k:True for k in bc.TRUE_KEYS}}
        w['no_external_route']=False
        with self.assertRaises(v10.GateError):proof(M,'direct',{'id':7,'project_id':2,'author_id':3,'status_id':1},{'ip':'172.20.0.2','port':3000},w,NET,'a'*64)
    def test_browser_result_gate(self):
        p,r,s=fixture();events,css,ids=validate_receipt(r,s,p,set());self.assertEqual(len(events),8);self.assertEqual(len(ids),8)
        p,r,s=fixture('direct');events,css,ids=validate_receipt(r,s,p,set());self.assertEqual(len(ids),7)
        for k,v in [('browser_checks_pass',False),('a31_full_pass',True),('browser_context_and_browser_closed',False),('issue_business_mutations',0),('requestfailed',[{}]),('browser_version','other'),('elapsed_seconds',241),('login_submission',{}),('rc',1)]:
            p,r,s=fixture();r[k]=v
            with self.subTest(k=k),self.assertRaises(v10.GateError):validate_receipt(r,s,p,set())
    def test_receipt_wrong_peer_pid_rid_replay_and_CDP(self):
        for bad in ('peer','rid','path','network','terminal','primary','css','secret','reverse','orphan','reuse_digest','wrong_css_path'):
            p,r,s=fixture()
            if bad=='peer':r['http_receipts'][0]['peer_ipv4']='172.20.0.9'
            elif bad=='rid':r['http_receipts'][1]['rid']=r['http_receipts'][0]['rid']
            elif bad=='path':r['http_receipts'][2]['method']='POST'
            elif bad=='network':r['network_audit']['pending']=1
            elif bad=='terminal':r['network_audit']['hops'][1]['terminal']='finished'
            elif bad=='primary':r['primary']['seed_ui']=r['primary']['reload']
            elif bad=='css':r['css']['sha256']='x'
            elif bad=='secret':r['http_receipts'][0]['cookie']='dummy'
            elif bad=='reverse':r['http_receipts'].reverse()
            elif bad=='orphan':r['network_audit']['hops'][2]['network_id_digest']='9'*64
            elif bad=='reuse_digest':r['network_audit']['hops'][4]['network_id_digest']=r['network_audit']['hops'][0]['network_id_digest']
            elif bad=='wrong_css_path':
                r['primary']['css']['path']='/images/logo.png';r['css']['path']='/images/logo.png';r['network_audit']['hops'][6]['path']='/images/logo.png'
            with self.subTest(k=bad),self.assertRaises(v10.GateError):validate_receipt(r,s,p,set())
        p,r,s=fixture()
        with self.assertRaises(v10.GateError):validate_receipt(r,s,p,{'proxy-rid-1'})
    def test_log_correlation_needs_real_independent_streams(self):
        p,r,s=fixture()
        rows,_,_=validate_receipt(r,s,p,set())
        app=[];gw=[]
        for e in rows:
            rid=e['request_id']
            if not e['static_asset']:app.extend([f'[{rid}] Started {e["method"]} "{e["path"]}" for 127.0.0.1',f'[{rid}] Completed {e["status"]} OK'])
            gw.append(json.dumps({'request_id':rid,'method':e['method'],'target':e['path'],'status':e['status'],'outcome':'complete','upstream':M+'.test:3000','bytes_in':1,'bytes_out':10}))
        a='\n'.join(app);g='\n'.join(gw)
        self.assertEqual(len(correlate(rows,a,g,M+'.test:3000')),8)
        for aa,gg in ((a.replace('Started GET "/login"','Started GET "/wrong"',1),g),(a,g+'\n'+gw[0]),(a,'\n'.join(gw[1:]))):
            with self.assertRaises(v10.GateError):correlate(rows,aa,gg,M+'.test:3000')
    def test_log_delta_and_background_health_boundaries(self):
        p,r,s=fixture()
        rows,_,_=validate_receipt(r,s,p,set())
        baseline={'app_stdout':'[old-health] Started GET "/healthz" for 127.0.0.1\n','app_stderr':'','gateway_stdout':'','gateway_stderr':''}
        app=['[old-health] Completed 200 OK','[new-health] Started GET "/healthz" for 127.0.0.1']
        gw=[]
        for e in rows:
            rid=e['request_id']
            if not e['static_asset']:
                app.extend([f'[{rid}] Started {e["method"]} "{e["path"]}"',f'[{rid}] Completed {e["status"]} OK'])
            gw.append(json.dumps({'request_id':rid,'method':e['method'],'target':e['path'],'status':e['status'],'outcome':'complete','upstream':M+'.test:3000','bytes_in':1,'bytes_out':10}))
        after={'app_stdout':baseline['app_stdout']+'\n'.join(app)+'\n','app_stderr':'','gateway_stdout':'\n'.join(gw)+'\n','gateway_stderr':''}
        result=correlate_phase(rows,baseline,after,M+'.test:3000',7)
        self.assertTrue(result['new_access_set_exact']);self.assertEqual(result['background_health']['cross_boundary_start'],1)
        self.assertEqual(result['background_health']['cross_boundary_end'],1)
        for tag in ('extra_post','orphan','rotation','extra_gw','raw_query','malformed'):
            bad=copy.deepcopy(after)
            if tag=='extra_post':bad['app_stdout']+='[unexpected] Started POST "/issues"\n[unexpected] Completed 201 Created\n'
            elif tag=='orphan':bad['app_stderr']+='[unknown] Completed 200 OK\n'
            elif tag=='rotation':bad['app_stdout']=bad['app_stdout'].removeprefix(baseline['app_stdout'])
            elif tag=='extra_gw':
                extra=json.loads(gw[0]);extra['request_id']='unknown';bad['gateway_stdout']+=json.dumps(extra)+'\n'
            elif tag=='raw_query':bad['gateway_stdout']=bad['gateway_stdout'].replace('/assets/application-123.css','/assets/application-123.css?v=1')
            elif tag=='malformed':bad['gateway_stdout']+='{"request_id":\n'
            with self.subTest(tag=tag),self.assertRaises(Exception):correlate_phase(rows,baseline,bad,M+'.test:3000',7)
        # Known static query is permitted in browser request/Redmine log, but
        # product gateway strips it by fixed source safeTarget before access log.
        self.assertTrue(bc.request_allowed(p['origin'],'GET',p['origin']+'/assets/application-123.css?v=1',7))
    def test_adapted_dom_token_header_gate(self):
        import types
        from urllib.parse import urlencode
        m=types.ModuleType('test_adapted_browser_contract')
        exec(compile(worker_inputs(HERE/'browser_origin')['browser_contract.py'],'adapted.csrf','exec'),m.__dict__)
        secret={'username':M+'-writer','password':'synthetic-password-for-test'}
        origin='http://'+M+'.test:3000'
        def make(token='known-csrf',origin_header=None):
            h={'Content-Type':'application/x-www-form-urlencoded'}
            if origin_header is not None:h['Origin']=origin_header
            return {'method':'POST','url':origin+'/login','headers':h,'postData':urlencode({**secret,'authenticity_token':token})}
        def guard():
            g=m.RequestGuard(origin,7,secret);self.assertTrue(g.permit({'method':'GET','url':origin+'/login','headers':{}}));g.form_token='known-csrf';return g
        g=guard();self.assertFalse(g.permit(make('wrong-token')))
        g=guard();self.assertFalse(g.permit(make(origin_header='http://else.test')))
        g=guard();self.assertTrue(g.permit(make(origin_header=origin)));self.assertIsNone(g.form_token)
        self.assertEqual(g.login_submission,{'csrf_matches_dom':True,'origin_header':'exact','referer_header':'not_observed','host_header':'not_observed'})
        self.assertFalse(g.permit(make()))
    def test_new_envelope_constructor_cleanup_bounds(self):
        with tempfile.TemporaryDirectory() as td:
            parent=Path(td);parent.chmod(0o700)
            env=parent/'new';identity=new_envelope(env)
            self.assertTrue(same_envelope(env,identity))
            other=parent/'unrelated';other.mkdir(mode=0o700)
            runtime=env/(M+'-private-runtime');runtime.mkdir(mode=0o700)
            (runtime/'synthetic').write_text('not a credential')
            bad=constructor_cleanup(env,identity,other,M);self.assertTrue(bad['manual_residual_check_required']);self.assertTrue(other.is_dir())
            bad=constructor_cleanup(env,(identity[0],identity[1]+1,identity[2]),runtime,M);self.assertFalse(bad['runtime_removed_or_absent']);self.assertTrue(runtime.is_dir())
            good=constructor_cleanup(env,identity,runtime,M);self.assertTrue(good['runtime_removed_or_absent']);self.assertFalse(runtime.exists());self.assertTrue(env.is_dir())
    def test_primary_actual_phase_order_declines_proxy_when_direct_fails(self):
        import types
        b=BrowserRun.__new__(BrowserRun);trace=[];b.endpoints={'direct':{'ip':'a'},'proxy':{'ip':'b'}};b.running_ids={'app':'a','db':'b'};b.db_cid='b';b.marker=M
        meta={'seed_id':7,'project_id':2,'writer_id':3,'tracker_id':1,'open_status_id':1}
        seed={'id':7,'project_id':2,'author_id':3,'tracker_id':1,'status_id':1,'is_closed':False,'subject':M+'-seed 中文工单','description':'A3.1 known persisted fixture 中文'}
        b.configuration=lambda:trace.append('config');b.preflight=lambda:trace.append('preflight');b.verify_worker_topology=lambda p:trace.append(p)
        b.client=lambda mode:types.SimpleNamespace(request=lambda *args:types.SimpleNamespace(status=200))
        b.wait_health=lambda *args,**kw:trace.append('ready');b.sql=lambda *a:'18.7';b.service_cid=lambda name,*a:b.running_ids[name]
        b.seed=lambda:meta;b.snapshot=lambda *a:[seed];b.business_projection=lambda *a:{'seed':True}
        with tempfile.TemporaryDirectory() as d:
            b.result=Path(d)
            def phase(mode,*args):
                trace.append(mode)
                raise v10.GateError('test direct failure')
            b.browser_phase=phase
            with self.assertRaises(v10.GateError):b.actual()
        self.assertIn('direct',trace);self.assertNotIn('proxy',trace)
    def test_budget_admission_is_absolute_fresh_and_has_fixed_floor(self):
        ns=10**9
        r={'window_start_unix_ns':100*ns,'outer_deadline_unix_ns':3700*ns,'recorded_unix_ns':300*ns,'runner_budget_seconds':3300}
        self.assertTrue(check_budget(r,2700,310*ns))
        for budget,now in [(2699,310*ns),(3301,310*ns),(3300,310*ns),(2700,361*ns),(2700,299*ns)]:
            with self.assertRaises(v10.GateError):check_budget(r,budget,now)
        r['outer_deadline_unix_ns']=3701*ns
        with self.assertRaises(v10.GateError):check_budget(r,2700,310*ns)
    def test_complete_host_receipt_mock_positive_and_mismatch(self):
        import types
        from unittest.mock import patch
        ns=10**9
        obs={'uid':1000,'gid':1000,'groups':[121,1000],'machine_sha256':'a'*64,'boot_id_sha256':'b'*64,
             'socket':{'canonical':'/run/docker.sock','uid':0,'gid':121,'mode':432,'device':26,'inode':192}}
        r={'schema':'a31-host-preflight-v1',**copy.deepcopy(obs),'daemon_id':'daemon-mock','docker_server':'29.1.3','compose_version':'Docker Compose version 2.40.3',
           'window_start_unix_ns':100*ns,'outer_deadline_unix_ns':3700*ns,'recorded_unix_ns':300*ns,'runner_budget_seconds':3200,
           'resource_projection':{'cpu_count':4,'available_memory_bytes':4*1024**3,'docker_free_bytes':15*1024**3,'workspace_free_bytes':5*1024**3}}
        with tempfile.TemporaryDirectory() as d:
            parent=Path(d);parent.chmod(0o700);receipt=parent/'receipt.json'
            a=types.SimpleNamespace(host_preflight=receipt,host_preflight_sha=None,docker_host='unix:///var/run/docker.sock',expected_daemon_id='daemon-mock',budget_seconds=2700,docker='/usr/bin/docker',compose_plugin=None)
            def write(x):
                receipt.write_text(json.dumps(x));receipt.chmod(0o600);a.host_preflight_sha=sha(receipt.read_bytes())
            with patch('integrated_runner.observe_actual_host',return_value=obs),patch('integrated_runner.binary_identity',return_value='/usr/bin/docker'),patch('integrated_runner.time.time_ns',return_value=310*ns):
                write(r);self.assertEqual(host_preflight(a),r)
                for k,v in [('groups',[1000,121]),('uid',0),('gid',121),('machine_sha256','c'*64),('boot_id_sha256','d'*64),('daemon_id','wrong'),('runner_budget_seconds',2699)]:
                    failed=copy.deepcopy(r);failed[k]=v;write(failed)
                    with self.subTest(k=k),self.assertRaises(v10.GateError):host_preflight(a)
                failed=copy.deepcopy(r);failed['socket']['inode']=999;write(failed)
                with self.assertRaises(v10.GateError):host_preflight(a)
                write(r);a.host_preflight_sha='0'*64
                with self.assertRaises(v10.GateError):host_preflight(a)
    def test_no_actual_deps(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(v10.GateError):verify_deps(Path(td))

if __name__=='__main__':unittest.main(verbosity=2)
