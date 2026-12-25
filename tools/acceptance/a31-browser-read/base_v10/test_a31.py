"""Pure unit checks only; no real Redmine/database/network/daemon."""
import base64
import errno
import hashlib
import io
import contextlib
import email.message
import time
from types import SimpleNamespace
import http.client
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs
from client import Client, Document, GateError, TransportConnectError, TransportReadError, decode_transport_reply
from run_a31 import Run, create_runtime, validate_model, validate_running, validate_network_inspect, POSTGRES, REDMINE, PYTHON_IMAGE, parse_seed_diagnostics, SEED_PHASES, KEY_PROOF_KEYS, persisted_form_field_checks, stopped_probe_projection, stopped_probe_pass, exact_network_peers, correlate_new_reads, correlate_stopped_gateway, validate_new_log_ids
from transport_worker import exchange, isolated_routes, topology, main as worker_main, TransportGate, WorkerDeadline, stopped_health, connections

MARKER='a31-0123456789abcdef'
AUTH=MARKER+'.test:3000'
NET='10.234.0.0/24'
ENDPOINTS={'direct':{'ip':'10.234.0.2','port':3000},'proxy':{'ip':'10.234.0.3','port':8080}}


def payload(mode,method,target,headers,body,timeout):
    return {'mode':mode,'authority':AUTH,'endpoints':ENDPOINTS,'subnet':NET,'method':method,'target':target,'headers':headers,'body_b64':base64.b64encode(body).decode() if body is not None else None,'timeout_s':timeout,'not_after_unix_ns':time.time_ns()+int(timeout*1e9)}


def transport(mode,method,target,headers,body,timeout):
    return exchange(payload(mode,method,target,headers,body,timeout),check_routes=lambda _subnet:True)


def client(mode,record,deadline=None):
    ep=ENDPOINTS[mode]
    return Client(AUTH,ep['port'],mode,record,deadline,dial_host=ep['ip'],transport=transport)


def dial_peer(conn,mode):
    ep=ENDPOINTS[mode];conn.sock.getpeername.return_value=(ep['ip'],ep['port'])


class FormTest(unittest.TestCase):
    def test_login_actual_fields(self):
        doc=Document(b'<form action="/login" method="post"><input type="hidden" name="authenticity_token" value="SYNTH"><input name="username"><input name="password" type="password"><input type="checkbox" name="autologin" value="1"><input type="submit" name="login" value="Login"></form>')
        form=doc.pick(lambda x:x.has('username') and x.has('password'))
        typ,body=form.encode({'username':'synthetic','password':'ONLY-TEST'})
        self.assertEqual(typ,'application/x-www-form-urlencoded')
        self.assertEqual(parse_qs(body.decode()),{'authenticity_token':['SYNTH'],'username':['synthetic'],'password':['ONLY-TEST']})

    def test_real_form_multipart_and_override(self):
        doc=Document('''<div id="loggedas">Logged in as <a>synthetic</a></div><form id="issue-form" method="post" action="/issues/12" enctype="multipart/form-data"><input type="hidden" name="authenticity_token" value="SYNTH"><input type="hidden" name="_method" value="patch"><input name="issue[subject]" value="title"><textarea name="issue[description]">中文</textarea><select name="issue[status_id]"><option value="1" selected>New</option><option value="2">Closed</option></select><input name="issue[is_private]" type="hidden" value="0"><input name="issue[is_private]" type="checkbox" value="1" checked><input name="attachment" type="file"></form>'''.encode())
        self.assertTrue(doc.logged_in('synthetic'));self.assertFalse(doc.logged_in('other'))
        f=doc.pick(lambda x:x.attrs.get('id')=='issue-form');self.assertEqual(f.one('_method'),'patch');self.assertEqual(f.one('issue[description]'),'中文')
        c,b=f.encode({'issue[status_id]':2,'issue[subject]':'改动'})
        self.assertTrue(c.startswith('multipart/form-data; boundary='));self.assertIn('改动'.encode(),b);self.assertIn(b'name="_method"\r\n\r\npatch',b);self.assertEqual(b.count(b'name="issue[is_private]"'),2);self.assertNotIn(b'name="attachment"',b)
        with self.assertRaises(GateError):f.encode({'issue[status_id]':3})
        with self.assertRaises(GateError):f.encode({'unexpected':'fail'})

    def test_textarea_html_first_lf_and_input_preprocessing(self):
        cases=[
            ('中文','中文'),
            ('\n中文','中文'),
            ('\n\n中文','\n中文'),
            ('\n\n\n中文','\n\n中文'),
            ('\r\n中文\r\n尾','中文\n尾'),
            ('\r中文\r尾','中文\n尾'),
            ('',''),
            ('\n',''),
            ('\n  中文  \n','  中文  \n'),
            ('\n中文 &amp; &lt; &#x1F600;','中文 & < 😀'),
            ('&#13;中文','\r中文'),
            ('\n&#13;中文','\r中文'),
        ]
        for i,(html,expected) in enumerate(cases):
            with self.subTest(case=i):
                doc=Document(('<form method="post"><textarea name="issue[description]">'+html+'</textarea></form>').encode())
                self.assertEqual(doc.forms[0].one('issue[description]'),expected)

    def test_rails_textarea_value_keeps_form_encode_and_real_newline(self):
        for html,expected in [('\n中文 &amp; 尾','中文 & 尾'),('\n\n中文 ','\n中文 ')]:
            body=('<form method="post"><input name="authenticity_token" value="SYNTH"><input name="issue[subject]" value="原值"><textarea name="issue[description]">'+html+'</textarea><select name="issue[status_id]"><option value="1">New</option><option value="2" selected>Closed</option></select></form>').encode()
            form=Document(body).forms[0]
            self.assertEqual(form.one('issue[subject]'),'原值')
            self.assertEqual(form.one('issue[status_id]'),'2')
            _,encoded=form.encode({})
            self.assertEqual(parse_qs(encoded.decode())['issue[description]'],[expected])

    def test_persisted_field_diagnostics_fixed_counts_no_values(self):
        row={'subject':'SYNTH-SUBJECT','description':'SYNTH-DESCRIPTION','status_id':7,'id':42}
        form=Document(b'<form><input name="issue[subject]" value="SYNTH-SUBJECT"><textarea name="issue[description]">\nSYNTH-DESCRIPTION</textarea><select name="issue[status_id]"><option value="7" selected>New</option></select></form>').forms[0]
        checks=persisted_form_field_checks(form,row)
        self.assertEqual(checks,{n:{'count':1,'exact_match':True} for n in ('issue[subject]','issue[description]','issue[status_id]')})
        form.pairs.append(('issue[subject]','SYNTH-FAKE'))
        form.pairs=[(k,'SYNTH-WRONG' if k=='issue[description]' else v) for k,v in form.pairs if k!='issue[status_id]']
        checks=persisted_form_field_checks(form,row)
        self.assertEqual(checks,{'issue[subject]':{'count':2,'exact_match':False},'issue[description]':{'count':1,'exact_match':False},'issue[status_id]':{'count':0,'exact_match':False}})
        self.assertNotIn('SYNTH',json.dumps(checks))

    def test_check_issue_records_failed_field_before_exact_gate(self):
        row={'id':42,'subject':'SYNTH-SUBJECT','description':'SYNTH-DESCRIPTION','status_id':7}
        actual='<div id="loggedas">synthetic</div><form id="issue-form"><input name="issue[subject]" value="SYNTH-SUBJECT"><textarea name="issue[description]">\nSYNTH-WRONG</textarea><select name="issue[status_id]"><option value="7">New</option></select></form>'
        page=Document(b'<div id="loggedas">synthetic</div>SYNTH-SUBJECT SYNTH-DESCRIPTION')
        edit=Document(actual.encode())
        with tempfile.TemporaryDirectory() as tmp:
            run=Run.__new__(Run);run.result=Path(tmp);run.issue_form_checks=[]
            fake=SimpleNamespace(mode='direct',page=lambda path:(SimpleNamespace(target=path),edit if path.endswith('/edit') else page))
            with self.assertRaisesRegex(GateError,'issue form persisted fields mismatch'):
                run.check_issue(fake,{'writer_login':'synthetic'},row)
            text=(run.result/'issue-form-field-checks.json').read_text()
            out=json.loads(text)[0]
            self.assertEqual(out['fields']['issue[description]'],{'count':1,'exact_match':False})
            self.assertTrue(out['fields']['issue[subject]']['exact_match'] and out['fields']['issue[status_id]']['exact_match'])
            self.assertNotIn('SYNTH',text)

    def test_missing_csrf_fails(self):
        f=Document(b'<form method="post"><input name="username"></form>').forms[0]
        with self.assertRaises(GateError):f.encode({'username':'x'})


class FakeResponse:
    version=11
    def __init__(self,body,status,rid,headers=None):
        self.body=body;self.status=status;self.headers=email.message.Message();
        if rid is not None:self.headers.add_header('X-Request-Id',rid)
        for k,v in (headers or {}).items():self.headers.add_header(k,v)
    def read(self,amount):return self.body[:amount]


class ClientTest(unittest.TestCase):
    def test_same_origin_no_remote_redirect(self):
        c=client('direct',lambda e:None)
        self.assertEqual(c.target('/issues/12?x=1'),' /issues/12?x=1'.strip())
        self.assertEqual(c.target('http://'+AUTH+'/issues/12#tab'),'/issues/12')
        for ref in ('http://127.0.0.1:12345/login','//external.invalid/secret','https://'+AUTH+'/login','http://user@'+AUTH+'/login'):
            with self.subTest(ref=ref), self.assertRaises(GateError):c.target(ref)

    def test_cookie_actual_origin_and_dial(self):
        events=[];c=client('proxy',events.append)
        r1=FakeResponse(b'login',200,'id-1',{'Content-Length':'5','Set-Cookie':'_redmine_session=SYNTH; Path=/; HttpOnly'})
        r2=FakeResponse(b'',302,'id-2',{'Content-Length':'0','Location':'/my/account'})
        with patch('transport_worker.http.client.HTTPConnection') as dial:
            conn=dial.return_value;dial_peer(conn,'proxy');conn.getresponse.side_effect=[r1,r2]
            c.request('GET','/login');c.request('POST','/login',body=b'password=SYNTH',content_type='application/x-www-form-urlencoded',referer='/login')
            self.assertEqual(dial.call_args.args,('10.234.0.3',8080));headers=conn.request.call_args.kwargs['headers'];self.assertEqual(headers['Host'],AUTH);self.assertEqual(headers['Origin'],'http://'+AUTH);self.assertEqual(headers['Referer'],'http://'+AUTH+'/login');self.assertEqual(headers['Cookie'],'_redmine_session=SYNTH');self.assertNotIn('X-Forwarded-Host',headers)
            self.assertNotIn('SYNTH',json.dumps(events));self.assertNotIn('password',json.dumps(events))

    def test_truncated_body_duplicate_rid_and_cross_origin_location_rejected(self):
        for response in (FakeResponse(b'one',200,'id',{'Content-Length':'4'}),FakeResponse(b'one',200,'id',{'Content-Length':'3','Transfer-Encoding':'chunked'}),FakeResponse(b'',302,'id',{'Location':'http://external.invalid/hidden'})):
            c=client('proxy',lambda e:None)
            with patch('transport_worker.http.client.HTTPConnection') as dial:
                dial_peer(dial.return_value,'proxy');dial.return_value.getresponse.return_value=response
                with self.assertRaises(GateError):c.request('GET','/login')
        c=client('proxy',lambda e:None)
        with patch('transport_worker.http.client.HTTPConnection') as dial:
            dial_peer(dial.return_value,'proxy');dial.return_value.getresponse.return_value=FakeResponse(b'',200,'same',{'Content-Length':'0'});c.request('GET','/login')
            with self.assertRaises(GateError):c.request('GET','/login')

    def test_static_no_rid_only_direct_and_api_secret_in_memory(self):
        events=[];c=client('direct',events.append)
        with patch('transport_worker.http.client.HTTPConnection') as dial:
            conn=dial.return_value;dial_peer(conn,'direct');conn.getresponse.side_effect=[FakeResponse(b'x',200,None,{'Content-Type':'text/css','Content-Length':'1'}),FakeResponse(b'{}',200,'api-id',{'Content-Length':'2'})]
            c.request('GET','/assets/demo.css',static=True); c.request('GET','/issues/12.json',api_credentials=('synthetic','ONLY-TEST'))
            self.assertIn('Authorization',conn.request.call_args.kwargs['headers']);self.assertNotIn('ONLY-TEST',json.dumps(events));self.assertNotIn('Authorization',json.dumps(events))
        c=client('proxy',lambda e:None)
        with patch('transport_worker.http.client.HTTPConnection') as dial:
            dial_peer(dial.return_value,'proxy');dial.return_value.getresponse.return_value=FakeResponse(b'x',200,None)
            with self.assertRaises(GateError):c.request('GET','/assets/demo.css',static=True)
        with self.assertRaises(GateError):c.request('GET','/login',api_credentials=('synthetic','ONLY-TEST'))

    def test_deadline_prevents_dial(self):
        c=client('proxy',lambda e:None,deadline=0)
        with patch('transport_worker.http.client.HTTPConnection') as dial:
            with self.assertRaises(GateError):c.request('GET','/login')
            dial.assert_not_called()

    def test_307_never_replays(self):
        c=client('proxy',lambda e:None)
        with patch('transport_worker.http.client.HTTPConnection') as dial:
            dial_peer(dial.return_value,'proxy');dial.return_value.getresponse.return_value=FakeResponse(b'',307,'id',{'Location':'/login'})
            result=c.request('POST','/login',body=b'token=SYNTH',content_type='application/x-www-form-urlencoded',referer='/login')
            with self.assertRaises(GateError):c.follow(result)
            self.assertEqual(dial.return_value.request.call_count,1)


class IsolationTest(unittest.TestCase):
    def test_network_inspect_json_identity_isolated_and_members(self):
        row={'Id':'netid','Name':MARKER+'_lab','Driver':'bridge','Internal':True,'EnableIPv4':True,'EnableIPv6':False,'Options':{'com.docker.network.bridge.gateway_mode_ipv4':'isolated'},'IPAM':{'Driver':'default','Config':[{'Subnet':NET}]},'Labels':{'com.docker.compose.project':MARKER},'Containers':{x:{} for x in ('db','app','gateway','client')}}
        ids=['db','app','gateway','client']
        self.assertEqual(validate_network_inspect(json.dumps([row]),MARKER,'netid',ids)['subnet'],NET)
        for raw in ([],[row,row],[dict(row,Id='foreign')],[dict(row,Internal=False)],[dict(row,Labels={})],[dict(row,Name='foreign_lab')],[dict(row,Options={})],[dict(row,IPAM={'Driver':'default','Config':[{'Subnet':NET,'Gateway':'10.234.0.1'}]}),dict(row,IPAM={'Driver':'foreign','Config':[{'Subnet':NET}]})],[dict(row,Containers={'foreign':{}})]):
            with self.assertRaises(GateError):validate_network_inspect(json.dumps(raw),MARKER,'netid',ids)

    def test_actual_runtime_projection_rejects_foreign_db_or_any_publish(self):
        runtime=Path('/private')
        net={MARKER+'_lab':{'NetworkID':'netid','IPAddress':'10.234.0.4','IPPrefixLen':24}}
        mounts=[{'Type':'volume','Name':MARKER+'_dbdata','Destination':'/var/lib/postgresql','RW':True}]
        args={'bindings':{},'publish_all':False,'privileged':False,'devices':[]}
        validate_running('db',MARKER,runtime,'netid',NET,mounts,net,{'5432/tcp':None},**args)
        for bad_mount,bad_net,bad_ports in [(dict(mounts[0],Name='foreign'),net,{}),(mounts[0],{'foreign':{'NetworkID':'netid'}},{}),(mounts[0],net,{'5432/tcp':[{'HostIp':'127.0.0.1','HostPort':'5432'}]})]:
            with self.assertRaises(GateError):validate_running('db',MARKER,runtime,'netid',NET,[bad_mount],bad_net,bad_ports,**args)
        with self.assertRaises(GateError):validate_running('db',MARKER,runtime,'netid',NET,mounts,net,{},**dict(args,bindings={'5432/tcp':[{}]}))

    def test_actual_client_rejects_docker_socket_or_capability(self):
        runtime=Path('/private');net={MARKER+'_lab':{'NetworkID':'netid','IPAddress':'10.234.0.5','IPPrefixLen':24}}
        mounts=[{'Type':'bind','Source':'/private/transport_worker.py','Destination':'/opt/a31/transport_worker.py','RW':False}]
        args={'bindings':{},'publish_all':False,'privileged':False,'devices':[],'user':'65532:65532','readonly':True,'tmpfs':{'/tmp':''},'capdrop':['ALL'],'security':['no-new-privileges:true']}
        validate_running('client',MARKER,runtime,'netid',NET,mounts,net,{},**args)
        with self.assertRaises(GateError):validate_running('client',MARKER,runtime,'netid',NET,mounts+[{'Type':'bind','Source':'/var/run/docker.sock','Destination':'/var/run/docker.sock','RW':True}],net,{},**args)
        with self.assertRaises(GateError):validate_running('client',MARKER,runtime,'netid',NET,mounts,net,{},**dict(args,capdrop=[]))
        with self.assertRaises(GateError):validate_running('client',MARKER,runtime,'netid',NET,mounts,net,{},**dict(args,capadd=['NET_ADMIN']))
        with self.assertRaises(GateError):validate_running('client',MARKER,runtime,'netid',NET,mounts,net,{},**dict(args,dns=['8.8.8.8']))

    def test_generated_private_configuration(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'private';creds,model,cfg=create_runtime(root,MARKER,'pulsegate-a31:test')
            self.assertEqual(creds['authority'],AUTH);self.assertEqual(model['services']['db']['image'],POSTGRES);self.assertEqual(model['services']['app']['image'],REDMINE);self.assertEqual(model['services']['client']['image'],PYTHON_IMAGE)
            self.assertTrue(all('ports' not in x for x in model['services'].values()));self.assertTrue(model['networks']['lab']['internal']);self.assertEqual(cfg['upstreams'][0]['endpoints'],[AUTH]);self.assertEqual(root.stat().st_mode & 0o777,0o700)
            for service in ('db','gateway','client'):model['services'][service]['networks']={'lab':None}
            model['networks']['lab']['name']=MARKER+'_lab'
            for name,v in model['volumes'].items():v['name']=MARKER+'_'+name
            for service in model['services'].values():
                service['volumes']=[{'type':'bind' if x.split(':')[0].startswith('/') else 'volume','source':x.split(':')[0],'target':x.split(':')[1],'read_only':x.endswith(':ro')} for x in service['volumes']]
            self.assertEqual((root/'gateway.json').stat().st_mode & 0o777,0o444);self.assertEqual((root/'probe-plugin'/'config').stat().st_mode & 0o777,0o755);self.assertEqual((root/'seed.rb').stat().st_mode & 0o777,0o444);self.assertEqual((root/'transport_worker.py').stat().st_mode & 0o777,0o444);self.assertFalse((root/'seed-secrets.json').exists())
            env=dict(line.split('=',1) for line in (root/'app.env').read_text().splitlines());self.assertNotIn('REDMINE_SECRET_KEY_BASE',env);self.assertRegex(env.get('SECRET_KEY_BASE',''),r'\A[0-9a-f]{128}\Z')
            validate_model(model,MARKER,'pulsegate-a31:test',root)
            model['networks']['lab']['ipam']={'config':[{'gateway':'10.234.0.1'}]}
            with self.assertRaises(GateError):validate_model(model,MARKER,'pulsegate-a31:test',root)
            model['networks']['lab'].pop('ipam')
            model['services']['client']['ports']=[{'host_ip':'127.0.0.1','target':3000}]
            with self.assertRaises(GateError):validate_model(model,MARKER,'pulsegate-a31:test',root)


class WorkerTest(unittest.TestCase):
    def test_no_default_route_and_fail_closed_policy(self):
        h='Iface Destination Gateway Flags RefCnt Use Metric Mask MTU Window IRTT\neth0 0000EA0A 00000000 0001 0 0 0 00FFFFFF 0 0 0\n'
        dummy='00000000000000000000000000000000 00 00000000000000000000000000000000 00 00000000000000000000000000000000 ffffffff 00000001 00000000 00200200 lo\n'
        loop='00000000000000000000000000000001 01 80 10 80 lo\n'
        self.assertTrue(isolated_routes(h,dummy,loop,NET))
        for bad4,bad6,bad_addr in [('',dummy,loop),('bad',dummy,loop),(h.splitlines()[0]+'\n',dummy,loop),(h+'eth0 00000000 0100EA0A 0003 0 0 0 00000000 0 0 0\n',dummy,loop),(h+'eth0 00010A0A 00000000 0001 0 0 0 00FFFFFF 0 0 0\n',dummy,loop),(h,dummy.replace('00200200 lo','00000001 eth0'),loop),(h,dummy,'fe800000000000000000000000000001 02 40 20 80 eth0\n')]:
            with self.assertRaises((TransportGate,ValueError)):isolated_routes(bad4,bad6,bad_addr,NET)
        args=payload('direct','GET','/login',{'Host':AUTH,'Connection':'close','Accept-Encoding':'identity'},None,1)
        with patch('transport_worker.http.client.HTTPConnection') as dial:
            self.assertEqual(exchange(dict(args,target='http://external.invalid/'),lambda _subnet:True)['kind'],'policy_error')
            self.assertEqual(exchange(args,lambda _subnet:False)['kind'],'policy_error');dial.assert_not_called()

    def test_topology_dns_only_exact_aliases_and_routes(self):
        request={'kind':'topology','authority':AUTH,'endpoints':ENDPOINTS,'subnet':NET,'not_after_unix_ns':time.time_ns()+15_000_000_000}
        with patch('transport_worker.socket.getaddrinfo') as dns:
            dns.side_effect=[[(None,None,None,None,('10.234.0.2',3000))],[(None,None,None,None,('10.234.0.3',8080))]]
            reply=topology(request,lambda _subnet:True);self.assertEqual(reply['kind'],'topology_ok')
            self.assertEqual([x.args[0] for x in dns.call_args_list],[AUTH.split(':')[0],'gateway'])
            dns.side_effect=[[(None,None,None,None,('10.234.0.99',3000))]]
            self.assertEqual(topology(request,lambda _subnet:True)['kind'],'policy_error')

    def test_peer_and_duplicate_headers_preserved(self):
        args=payload('direct','GET','/login',{'Host':AUTH,'Connection':'close','Accept-Encoding':'identity'},None,1)
        with patch('transport_worker.http.client.HTTPConnection') as dial:
            conn=dial.return_value;dial_peer(conn,'direct')
            fake=FakeResponse(b'ok',200,'id',{'Content-Length':'2','Set-Cookie':'a=1; Path=/'})
            fake.headers.add_header('Set-Cookie','b=2; Path=/');conn.getresponse.return_value=fake
            reply=exchange(args,lambda _subnet:True);self.assertEqual(reply['kind'],'ok')
            actual=decode_transport_reply(reply,'10.234.0.2',3000);self.assertEqual(actual.headers.get_all('Set-Cookie'),['a=1; Path=/','b=2; Path=/']);self.assertEqual(actual.body,b'ok')
            conn.sock.getpeername.return_value=('10.234.0.99',3000);self.assertEqual(exchange(args,lambda _subnet:True)['kind'],'policy_error')

    def test_connect_vs_read_or_exec_failure_not_equivalent(self):
        args=payload('direct','GET','/healthz',{'Host':AUTH,'Connection':'close','Accept-Encoding':'identity'},None,1)
        with patch('transport_worker.http.client.HTTPConnection') as dial:
            conn=dial.return_value;conn.connect.side_effect=ConnectionRefusedError()
            reply=exchange(args,lambda _subnet:True);self.assertEqual(reply['kind'],'connect_error')
            with self.assertRaises(TransportConnectError):decode_transport_reply(reply,'10.234.0.2',3000)
            conn.connect.side_effect=None;dial_peer(conn,'direct');conn.getresponse.side_effect=http.client.IncompleteRead(b'a')
            reply=exchange(args,lambda _subnet:True);self.assertEqual(reply['kind'],'read_or_protocol_error')
            with self.assertRaises(TransportReadError):decode_transport_reply(reply,'10.234.0.2',3000)
            with self.assertRaises(GateError):decode_transport_reply({'kind':'policy_error','exception_type':'TransportGate'},'10.234.0.2',3000)

    def test_worker_absolute_alarm_and_late_request_refused(self):
        request=payload('direct','GET','/login',{'Host':AUTH,'Connection':'close','Accept-Encoding':'identity'},None,1)
        request['not_after_unix_ns']=time.time_ns()-1
        with patch('transport_worker.sys.stdin',SimpleNamespace(buffer=io.BytesIO(json.dumps(request).encode()))),patch('transport_worker.http.client.HTTPConnection') as dial,contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(worker_main(),0);self.assertEqual(json.loads(out.getvalue())['kind'],'deadline_error');dial.assert_not_called()
        request['timeout_s']=0.02;request['not_after_unix_ns']=time.time_ns()+1_000_000_000
        with patch('transport_worker.sys.stdin',SimpleNamespace(buffer=io.BytesIO(json.dumps(request).encode()))),patch('transport_worker.exchange',side_effect=lambda _req:time.sleep(0.2)),contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(worker_main(),0);self.assertEqual(json.loads(out.getvalue())['kind'],'deadline_error')
        with self.assertRaises(GateError):decode_transport_reply({'kind':'deadline_error','exception_type':'WorkerDeadline'},'10.234.0.2',3000)

    def test_stop_requires_same_full_cid_and_real_exited_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            run=Run.__new__(Run);run.result=Path(tmp);cid='a'*64
            run.service_cid=lambda name,gate:cid; run.cc=lambda args,gate,**kw:SimpleNamespace(stdout='')
            state={'stop-app-before-running':'true','stop-app-after-id':cid,'stop-app-after-running':'false','stop-app-after-status':'exited'}
            def fake_dc(args,gate,**kw):
                if gate=='stop-owned-app':
                    self.assertEqual(args,['stop',cid]);return SimpleNamespace(stdout='')
                return SimpleNamespace(stdout=state[gate])
            run.dc=fake_dc;run.stop_owned_app()
            self.assertEqual(json.loads((run.result/'owned-app-stopped-state.json').read_text())['cid'],cid)
            (run.result/'owned-app-stopped-state.json').unlink()
            state['stop-app-after-running']='true'
            with self.assertRaises(GateError):run.stop_owned_app()
            self.assertFalse((run.result/'owned-app-stopped-state.json').exists())

    def test_cleanup_references_disallows_foreign_endpoint_or_volume(self):
        run=Run.__new__(Run);run.marker=MARKER;own='a'*64
        names={'containers':{MARKER+'-app-1':own},'networks':{MARKER+'_lab':'netid'},'volumes':{MARKER+'_dbdata':MARKER+'_dbdata'}}
        data={'cleanup-network-identity':json.dumps([{'Id':'netid','Name':MARKER+'_lab','Internal':True,'Driver':'bridge','Options':{'com.docker.network.bridge.gateway_mode_ipv4':'isolated'},'Labels':{'com.docker.compose.project':MARKER},'Containers':{own:{}}}]),'cleanup-volume-identity':json.dumps([{'Name':MARKER+'_dbdata','Driver':'local','Options':None,'Labels':{'com.docker.compose.project':MARKER}}]),'cleanup-volume-references':own}
        run.dc=lambda args,gate:SimpleNamespace(stdout=data[gate])
        self.assertEqual(run.cleanup_references(names)['volumes'][MARKER+'_dbdata']['references'],[own])
        data['cleanup-volume-references']='foreign'
        with self.assertRaises(GateError):run.cleanup_references(names)

    def test_host_exec_only_fixed_worker_and_private_stdin(self):
        with tempfile.TemporaryDirectory() as tmp:
            run=Run.__new__(Run);run.result=Path(tmp);run.client_cid='c'*64;run.endpoints=ENDPOINTS;run.subnet=NET;run.creds={'authority':AUTH};run.deadline=time.monotonic()+10;run.transport_receipts=[]
            run.service_cid=lambda name,gate:run.client_cid
            def fake_dc(args,gate,**kw):
                self.assertEqual(args,['exec','-i','--user','65532:65532',run.client_cid,'python3','-B','/opt/a31/transport_worker.py'])
                self.assertNotIn('PRIVATE-TEST',str(args));self.assertIn('PRIVATE-TEST',kw['private_input'])
                return SimpleNamespace(stdout=json.dumps({'kind':'connect_error','exception_type':'ConnectionRefusedError'}))
            run.dc=fake_dc
            result=run.transport('direct','GET','/login',{'Cookie':'PRIVATE-TEST'},None,1)
            self.assertEqual(result['kind'],'connect_error');self.assertNotIn('PRIVATE-TEST',(run.result/'transport-receipts.json').read_text())


class SeedDiagnosticTest(unittest.TestCase):
    marker='a31-0123456789abcdef'

    @classmethod
    def metadata(cls):
        return dict(marker=cls.marker,project_id=1,project_identifier=cls.marker,writer_id=2,writer_login=cls.marker+'-writer',viewer_id=3,viewer_login=cls.marker+'-viewer',tracker_id=1,open_status_id=1,closed_status_id=5,seed_id=1,redmine_version='6.1.7',redmine_full_version='6.1.7.stable')

    @classmethod
    def parse(cls,stdout,stderr,rc):
        return parse_seed_diagnostics(stdout,stderr,rc,cls.marker)

    @staticmethod
    def line(phase,event,**values):
        return 'A31_SEED_DIAG '+json.dumps(dict(phase=phase,event=event,**values))

    @classmethod
    def successful(cls, metadata=None):
        if metadata is None: metadata=json.dumps(cls.metadata())
        rows=[]
        for phase in SEED_PHASES:
            rows.append(cls.line(phase,'entry'))
            if phase=='rails_key_contract':rows.append('A31_KEY_PROOF '+json.dumps({k:True for k in KEY_PROOF_KEYS}))
            if phase=='complete':rows.append('A31_SEED '+metadata)
            rows.append(cls.line(phase,'success'))
        return '\n'.join(rows)

    def test_success_exact_sequence_and_booleans_only(self):
        receipt,meta=self.parse('RAW_PRIVATE_TEST\n'+self.successful(),'RAW_PRIVATE_TEST',0)
        self.assertTrue(receipt['controlled_success']);self.assertEqual(meta,self.metadata())
        self.assertEqual(len(receipt['events']),2*len(SEED_PHASES));self.assertTrue(all(receipt['key_proof_booleans'].values()));self.assertNotIn('RAW_PRIVATE_TEST',json.dumps(receipt))

    def test_controlled_exception_partial_write_unknown(self):
        prefix='\n'.join([self.line('entry','entry'),self.line('entry','success'),self.line('runtime_identity','entry'),self.line('runtime_identity','error',error_class='ArgumentError',error_code='STAGE_EXCEPTION')])
        receipt,meta=self.parse(prefix+'\nraw-secret-to-drop','secret-to-drop',1)
        self.assertEqual(receipt['classification'],'controlled_seed_stage_error');self.assertTrue(receipt['partial_write_state_unknown']);self.assertIsNone(meta);self.assertNotIn('secret-to-drop',json.dumps(receipt))
        self.assertEqual(receipt['events'][-1]['error_code'],'STAGE_EXCEPTION')

    def test_missing_sentinel_before_entry_unclassified_fixed_hint_only(self):
        raw='secret-bearing stderr discarded'
        receipt,meta=self.parse('a secret raw log',raw,1);self.assertEqual(receipt['classification'],'before_seed_entry_or_unclassified');self.assertIsNone(receipt['fixed_boot_hint']);self.assertIsNone(meta)
        receipt,_=self.parse('',raw+" Missing "+chr(96)+"secret_key_base"+chr(96)+" for 'production' environment",1)
        self.assertEqual(receipt['fixed_boot_hint'],'RAILS_BOOT_MISSING_SECRET_KEY_BASE_SIGNATURE');self.assertNotIn(raw,json.dumps(receipt));self.assertTrue(receipt['partial_write_state_unknown'])

    def test_reject_forged_duplicate_out_of_order_and_raw_secret(self):
        cases=[self.line('project','success'),self.line('entry','entry',password='SECRET-RAW'),'A31_SEED_DIAG {"phase":"entry","phase":"entry","event":"entry"}',
               self.line('entry','entry')+'\n'+self.line('entry','error',error_class='SECRET-RAW',error_code='STAGE_EXCEPTION'),
               self.line('entry','entry')+'\n'+self.line('entry','error',error_class='SeedGate',error_code='PROJECT_VISIBILITY'),
               self.successful().replace('A31_KEY_PROOF ','A31_KEY_PROOF {"present":"SECRET-RAW"}\nA31_KEY_PROOF ',1),
               self.successful().replace('"effective_matches": true','"effective_matches": false')]
        for raw in cases:
            with self.subTest(case=cases.index(raw)):
                receipt,meta=self.parse(raw,'SECRET-RAW',0);self.assertFalse(receipt['controlled_success']);self.assertIsNone(meta);self.assertNotIn('SECRET-RAW',json.dumps(receipt))
        receipt,meta=self.parse(self.successful(),'SECRET-RAW',1);self.assertFalse(receipt['controlled_success']);self.assertIsNone(meta)

    def test_invalid_metadata_cannot_mark_success_or_retain_raw(self):
        good=self.metadata()
        cases=['garbage SECRET-RAW',json.dumps(good)[:-1]+',"marker":"'+self.marker+'"}',json.dumps(dict(good,marker='SECRET-RAW')),json.dumps(dict(good,writer_id=True)),json.dumps(dict(good,seed_id=0)),json.dumps(dict(good,redmine_full_version='6.1.7.SECRET-RAW')),json.dumps(dict(good,password='SECRET-RAW')),json.dumps([good])]
        for i,raw in enumerate(cases):
            with self.subTest(case=i):
                receipt,meta=self.parse(self.successful(raw),'SECRET-RAW',0)
                self.assertEqual(receipt['classification'],'invalid_or_forged_controlled_receipt')
                self.assertFalse(receipt['controlled_success']);self.assertTrue(receipt['partial_write_state_unknown'])
                self.assertIsNone(meta);self.assertNotIn('SECRET-RAW',json.dumps(receipt))

    def test_actual_seed_wrapper_syntax_and_no_raw_failure_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            r=Run.__new__(Run);r.result=Path(tmp);r.running_ids={'app':'a'*64};r.marker=self.marker;r.creds={'writer_password':'ONLY-SYNTHETIC','viewer_password':'ONLY-SYNTHETIC'};r.service_cid=lambda *_:r.running_ids['app']
            def fake_dc(args,gate,**kw):
                if gate=='seed-ruby-syntax':
                    self.assertIn(r.running_ids['app'],args);return SimpleNamespace(returncode=0,stdout='Syntax OK',stderr='')
                self.assertEqual(args[:4],['exec','-i','--user','redmine']);self.assertEqual(args[4],r.running_ids['app'])
                self.assertNotIn('ONLY-SYNTHETIC',str(args));self.assertIn('ONLY-SYNTHETIC',kw['private_input']);self.assertFalse(kw['ok'])
                return SimpleNamespace(returncode=1,stdout='untrusted raw output ONLY-SYNTHETIC',stderr='ONLY-SYNTHETIC')
            r.dc=fake_dc
            with self.assertRaises(GateError):r.seed()
            data=json.loads((r.result/'seed-diagnostics.json').read_text())
            self.assertFalse(data['controlled_success']);self.assertEqual(data['classification'],'before_seed_entry_or_unclassified');self.assertFalse((r.result/'seed.json').exists())
            self.assertNotIn('ONLY-SYNTHETIC',(r.result/'seed-diagnostics.json').read_text())

    def test_seed_refuses_app_replacement_between_syntax_and_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            r=Run.__new__(Run);r.result=Path(tmp);r.marker=self.marker;r.running_ids={'app':'a'*64};r.creds={}
            ids=iter(['a'*64,'b'*64]);r.service_cid=lambda *_:next(ids)
            calls=[]
            def fake_dc(args,gate,**kw):
                calls.append(gate);return SimpleNamespace(returncode=0,stdout='Syntax OK',stderr='')
            r.dc=fake_dc
            with self.assertRaises(GateError):r.seed()
            self.assertEqual(calls,['seed-ruby-syntax'])
            self.assertFalse((r.result/'seed.json').exists())
            self.assertFalse((r.result/'seed-diagnostics.json').exists())



class RecoverySupplementTest(unittest.TestCase):
    @staticmethod
    def stopped_request():
        return dict(payload('direct','GET','/healthz',{'Host':MARKER+'.test','Connection':'close','Accept-Encoding':'identity'},None,15),kind='stopped_health',connect_timeout_s=5)

    def stopped_worker(self,conn_effect=None,read_effect=None,peer=None,remaining=14):
        started=time.monotonic_ns()
        with patch('transport_worker.http.client.HTTPConnection') as dial:
            c=dial.return_value;c.connect.side_effect=conn_effect
            c.sock.getpeername.return_value=peer or ('10.234.0.2',3000)
            c.getresponse.side_effect=read_effect;c.getresponse.return_value=FakeResponse(b'yes',200,'abc')
            result=stopped_health(self.stopped_request(),started,started+int(remaining*1e9),check_routes=lambda _:True)
            self.assertEqual(dial.call_args.kwargs['timeout'],5)
            self.assertFalse(c.request.called if conn_effect is not None or remaining<6 or peer is not None else False)
            return result

    def test_stopped_connect_exact_class_and_timing(self):
        for exc,code in [(TimeoutError(),'CONNECT_TIMEOUT'),(ConnectionRefusedError(errno.ECONNREFUSED,'RAW-SYNTH'),'CONNECTION_REFUSED'),(OSError(errno.EHOSTUNREACH,'RAW-SYNTH'),'HOST_UNREACHABLE'),(OSError(errno.ENETUNREACH,'RAW-SYNTH'),'NETWORK_UNREACHABLE')]:
            with self.subTest(code=code):
                r=stopped_probe_projection(self.stopped_worker(conn_effect=exc))
                self.assertTrue(stopped_probe_pass(r));self.assertEqual(r['phase'],'connect');self.assertEqual(r['error_code'],code)
                self.assertGreater(r['remaining_at_connect_ns'],5_500_000_000);self.assertFalse(r['request_sent'])
                self.assertNotIn('RAW-SYNTH',json.dumps(r))

    def test_stopped_deadline_read_other_os_error_and_peer_reject(self):
        for receipt in [self.stopped_worker(conn_effect=WorkerDeadline()),self.stopped_worker(conn_effect=OSError(errno.EACCES,'RAW')),self.stopped_worker(read_effect=TimeoutError()),self.stopped_worker(peer=('10.234.0.3',3000)),self.stopped_worker(remaining=4),self.stopped_worker()]:
            r=stopped_probe_projection(receipt)
            self.assertFalse(stopped_probe_pass(r));self.assertNotIn('RAW',json.dumps(r))
        self.assertEqual(self.stopped_worker(read_effect=TimeoutError())['phase'],'read')
        self.assertEqual(self.stopped_worker(conn_effect=WorkerDeadline())['kind'],'deadline_error')

    def test_stopped_probe_forged_phase_timer_boolean_and_extra_field_fail(self):
        r=self.stopped_worker(conn_effect=TimeoutError())
        for changes in [{'phase':'read'},{'worker_elapsed_ns':r['worker_budget_ns']},{'remaining_at_connect_ns':5_000_000_000},{'phase_elapsed_ns':6_000_000_000},{'isolated_routes_verified':False},{'request_sent':True},{'peer_verified':True},{'error_code':'OTHER_CONNECT_OS_ERROR'}]:
            trial=dict(r,**changes)
            try:trial=stopped_probe_projection(trial)
            except GateError:continue
            self.assertFalse(stopped_probe_pass(trial))
        with self.assertRaises(GateError):stopped_probe_projection(dict(r,raw='RAW-SYNTH'))

    def test_supplement_prohibits_issue_post_at_host_and_worker(self):
        run=Run.__new__(Run)
        with self.assertRaisesRegex(GateError,'prohibits issue writes'):run.transport('proxy','POST','/issues/1',{},b'x',1)
        headers={'Host':AUTH,'Connection':'close','Accept-Encoding':'identity','Content-Type':'application/x-www-form-urlencoded','Content-Length':'1','Origin':'http://'+AUTH,'Referer':'http://'+AUTH+'/issues/1'}
        with self.assertRaises(TransportGate):connections(payload('proxy','POST','/issues/1',headers,b'x',1))

    @staticmethod
    def event(rid,mode='proxy',method='GET',path='/login',status=200,static=False):
        return {'mode':mode,'method':method,'path':path,'status':status,'request_id':rid,'static_asset':static,'body_sha256':'a'*64,'body_bytes':17}

    @staticmethod
    def gateway(e,outcome='complete',upstream=AUTH):
        return json.dumps({'request_id':e['request_id'],'method':e['method'],'target':e['path'],'status':e['status'],'outcome':outcome,'upstream':upstream,'bytes_in':0,'bytes_out':17})

    @staticmethod
    def app(e):
        return '[{}] Started {} "{}" at now\n[{}] Completed {} OK in 1ms'.format(e['request_id'],e['method'],e['path'],e['request_id'],e['status'])

    def test_new_log_exact_scope_duplicate_path_and_missing_receipt_gate(self):
        direct=self.event('direct-new','direct');proxy=self.event('proxy-new');asset=self.event('proxy-css',path='/assets/a.css',static=True)
        rows=[direct,proxy,asset];app='\n'.join([self.app(direct),self.app(proxy),'RAW-SYNTH']);gw='\n'.join([self.gateway(proxy),self.gateway(asset)])
        result=correlate_new_reads(rows,app,gw,AUTH);self.assertEqual(len(result),3);self.assertNotIn('RAW-SYNTH',json.dumps(result))
        for bad_app,bad_gw in [(app+'\n'+self.app(proxy),gw),(app,gw+'\n'+self.gateway(proxy)),(app.replace('Completed 200','Completed 500'),gw),(app,gw.replace('/login','/wrong')),(app,gw.replace(AUTH,'other.invalid:3000')),(app,'')]:
            with self.assertRaises(GateError):correlate_new_reads(rows,bad_app,bad_gw,AUTH)
        with self.assertRaises(GateError):validate_new_log_ids([proxy,dict(proxy,mode='direct')])

    def test_stopped_gateway_exact_body_outcome_empty_vs_selected_upstream(self):
        for status,body,outcome,upstream in [(502,b'bad gateway\n','connect_failure',AUTH),(502,b'bad gateway\n','dns_failure',AUTH),(504,b'gateway timeout\n','timeout',AUTH),(504,b'gateway timeout\n','timeout',''),(503,b'no healthy upstream\n','no_healthy_upstream',''),(503,b'upstream circuit is open\n','circuit_open','')]:
            e=dict(self.event('fault-new',status=status),body_bytes=len(body),body_sha256=hashlib.sha256(body).hexdigest())
            r=correlate_stopped_gateway(e,body,'text/plain','',self.gateway(e,outcome,upstream),AUTH)
            self.assertEqual(r['outcome'],outcome);self.assertEqual(r['no_healthy_upstream_observed'],outcome=='no_healthy_upstream')
        body=b'no healthy upstream\n';e=dict(self.event('fault-new',status=503),body_bytes=len(body),body_sha256=hashlib.sha256(body).hexdigest())
        for invalid_body,invalid_outcome,upstream,extra_app in [(b'gateway is overloaded\n','overloaded','', ''),(body,'timeout','', ''),(body,'no_healthy_upstream',AUTH,''),(body,'no_healthy_upstream','',self.app(e)),(b'no healthy upstream','no_healthy_upstream','','')]:
            with self.assertRaises(GateError):correlate_stopped_gateway(e,invalid_body,'text/plain',extra_app,self.gateway(e,invalid_outcome,upstream),AUTH)
        with self.assertRaises(GateError):correlate_stopped_gateway(e,body,'text/plain','',self.gateway(e,'no_healthy_upstream','')+'\n'+self.gateway(e,'no_healthy_upstream',''),AUTH)
        with self.assertRaises(GateError):correlate_stopped_gateway(dict(e,body_sha256='b'*64),body,'text/plain','',self.gateway(e,'no_healthy_upstream',''),AUTH)

    def test_network_exact_peers_reject_foreign_or_reassigned_stopped_ip(self):
        row={'Id':'netid','Name':MARKER+'_lab','Driver':'bridge','Internal':True,'EnableIPv4':True,'EnableIPv6':False,'Labels':{'com.docker.compose.project':MARKER},'Options':{'com.docker.network.bridge.gateway_mode_ipv4':'isolated'},'IPAM':{'Driver':'default','Config':[{'Subnet':NET}]},'Containers':{'a':{'IPv4Address':'10.234.0.3/24','IPv6Address':''}}}
        proof=exact_network_peers(json.dumps([row]),MARKER,'netid',{'a':'10.234.0.3'},'10.234.0.2');self.assertTrue(proof['stopped_ip_unclaimed'])
        for wrong,expected,excluded in [(dict(row,Containers={'a':{'IPv4Address':'10.234.0.2/24'}}),{'a':'10.234.0.2'},'10.234.0.2'),(dict(row,Containers=dict(row['Containers'],foreign={'IPv4Address':'10.234.0.5/24'})),{'a':'10.234.0.3'},'10.234.0.2'),(row,{'a':'10.234.0.4'},'10.234.0.2')]:
            with self.assertRaises(GateError):exact_network_peers(json.dumps([wrong]),MARKER,'netid',expected,excluded)


if __name__=='__main__':unittest.main(verbosity=2)
