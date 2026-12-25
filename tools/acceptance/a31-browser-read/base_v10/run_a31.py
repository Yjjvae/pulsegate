#!/usr/bin/env python3
"""One disposable, single-instance A3.1 run. No automatic execution or retries of writes."""
import argparse
import base64
import ipaddress
from collections import Counter
import hashlib
import http.client
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import time
import urllib.parse as url
from client import Client, Document, GateError, TransportConnectError, TransportReadError, require

HERE = Path(__file__).resolve().parent
BASE = '2c695443a9acc9a338aa02ebf42b1cd8b8c5b55c'
TREE = 'be4a67804c30012baf2462c3efdeb7f232973cc1'
REDMINE = 'redmine@sha256:a5ba55df60dcc189e42bfc5ee47eaa03221c11d499cce4b8600c030dbb7cb8f1'
POSTGRES = 'postgres@sha256:64c8b0d31e4ab6ea665e8426ea406a94bf52de3c05b3a4a8bf713704eefa9328'
PYTHON_IMAGE = 'python@sha256:2986c55feb36e6cae00fa1fefb454283e4b33f35e75ff8bdd123b134130be301'
PYTHON_VERSION = '3.12.12'
PYTHON_INDEX_SHA = '593bd06efe90efa80dc4eee3948be7c0fde4134606dd40d8dd8dbcade98e669c'
PYTHON_MANIFEST_SHA = '2986c55feb36e6cae00fa1fefb454283e4b33f35e75ff8bdd123b134130be301'
SOURCE_SHA = 'f129de943e0d86314e248c77487ca17e2a80bf3ff1c825bde0a6f72b47fcaf13'
class DeadlineExceeded(RuntimeError): pass


NAME = re.compile(r'a31-[a-f0-9]{16}\Z')


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def put(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')


def verify_stage():
    expected = {}
    for line in (HERE / 'SHA256SUMS').read_text().splitlines():
        sha, path = line.split('  ', 1)
        p = PurePosixPath(path)
        require(not p.is_absolute() and '..' not in p.parts and path not in expected and re.fullmatch('[a-f0-9]{64}', sha), 'invalid stage manifest')
        require((HERE / path).is_file() and not (HERE / path).is_symlink() and digest(HERE / path) == sha, 'stage input checksum mismatch')
        expected[path] = sha
    require(set(expected) == {'client.py','run_a31.py','seed.rb','plugin/init.rb','plugin/config/routes.rb','source.tar','test_a31.py','PLAN.md','transport_worker.py','python-image-lock.json','python-index.json','python-amd64-manifest.json'}, 'unexpected input set')
    require(expected['source.tar'] == SOURCE_SHA, 'wrong candidate source archive')
    require(expected['python-index.json']==PYTHON_INDEX_SHA and expected['python-amd64-manifest.json']==PYTHON_MANIFEST_SHA,'wrong official Python metadata')
    lock=json.loads((HERE/'python-image-lock.json').read_text());index=json.loads((HERE/'python-index.json').read_text());amd=json.loads((HERE/'python-amd64-manifest.json').read_text())
    candidates=[x for x in index['manifests'] if x.get('platform',{}).get('os')=='linux' and x.get('platform',{}).get('architecture')=='amd64']
    require(len(candidates)==1 and candidates[0]['digest']=='sha256:'+PYTHON_MANIFEST_SHA and lock['image']==PYTHON_IMAGE and lock['runtime_version_required']==PYTHON_VERSION and lock['platform']=='linux/amd64' and lock['config_digest']==amd['config']['digest'] and lock['layer_bytes_fetched']==0,'Python image lock mismatch')
    plugin=HERE/'plugin';require(not plugin.is_symlink() and {str(x.relative_to(plugin)) for x in plugin.rglob('*')}=={'init.rb','config','config/routes.rb'} and all(not x.is_symlink() for x in plugin.rglob('*')), 'unexpected plugin file or symlink')
    return expected


def create_runtime(root, marker, gateway):
    require(NAME.fullmatch(marker) is not None, 'invalid project name')
    authority = marker + '.test:3000'
    password = secrets.token_hex(24)
    credentials = {'marker': marker, 'authority': authority, 'writer_password': secrets.token_urlsafe(30), 'viewer_password': secrets.token_urlsafe(30)}
    root.mkdir(mode=0o700)
    (root / 'docker-config').mkdir(mode=0o700)
    # Synthetic account passwords stay in process memory; seed receives JSON via stdin.
    (root / 'db.env').write_text('POSTGRES_USER=redmine\nPOSTGRES_DB=redmine\nPOSTGRES_PASSWORD=' + password + '\n')
    (root / 'app.env').write_text('REDMINE_DB_POSTGRES=db\nREDMINE_DB_PORT=5432\nREDMINE_DB_DATABASE=redmine\nREDMINE_DB_USERNAME=redmine\nREDMINE_DB_PASSWORD=' + password + '\nSECRET_KEY_BASE=' + secrets.token_hex(64) + '\nRAILS_LOG_TO_STDOUT=1\nRAILS_SERVE_STATIC_FILES=1\n')
    for f in ('db.env','app.env'):
        (root / f).chmod(0o600)
    config = {'server': {'listen_host':'0.0.0.0','listen_port':8080,'io_threads':2,'idle_timeout_ms':30000,'header_timeout_ms':5000,'body_timeout_ms':30000,'graceful_shutdown_ms':15000,'max_connections':256,'max_header_bytes':16384,'max_body_bytes':1048576}, 'routes':[{'path_prefix':'/','upstream':'redmine-a31'}], 'upstreams':[{'name':'redmine-a31','endpoints':[authority],'connect_timeout_ms':1000,'response_timeout_ms':10000,'downstream_write_timeout_ms':5000,'max_connections_per_endpoint':16}], 'logging':{'level':'info','format':'json'}}
    put(root / 'gateway.json', config)
    (root / 'gateway.json').chmod(0o444)
    # Private host parent remains 0700; nonroot container must traverse the plugin mount.
    plugin=root/'probe-plugin';shutil.copytree(HERE/'plugin',plugin)
    for path in [plugin,*plugin.rglob('*')]: path.chmod(0o755 if path.is_dir() else 0o444)
    seed_copy=root/'seed.rb';shutil.copyfile(HERE/'seed.rb',seed_copy);seed_copy.chmod(0o444)
    worker=root/'transport_worker.py';shutil.copyfile(HERE/'transport_worker.py',worker);worker.chmod(0o444)
    # JSON is YAML-compatible; Compose mounts only these explicit test paths.
    app_mounts = [str(plugin) + ':/usr/src/redmine/plugins/pulsegate_probe:ro', str(seed_copy) + ':/run/a31/seed.rb:ro', 'attachments:/usr/src/redmine/files']
    model = {'name': marker, 'services': {
        'db': {'image':POSTGRES,'pull_policy':'never','env_file':['db.env'],'volumes':['dbdata:/var/lib/postgresql'],'networks':['lab'],'healthcheck':{'test':['CMD-SHELL','pg_isready -U redmine -d redmine'],'interval':'3s','timeout':'3s','retries':45}},
        'app': {'image':REDMINE,'pull_policy':'never','env_file':['app.env'],'volumes':app_mounts,'networks':{'lab':{'aliases':[marker+'.test']}},'depends_on':{'db':{'condition':'service_healthy'}}},
        'gateway': {'image':gateway,'pull_policy':'never','volumes':[str(root/'gateway.json')+':/etc/pulsegate/config.yaml:ro'],'networks':['lab'],'init':True,'read_only':True,'tmpfs':['/tmp'],'security_opt':['no-new-privileges:true'],'stop_grace_period':'20s'},
        'client': {'image':PYTHON_IMAGE,'pull_policy':'never','platform':'linux/amd64','user':'65532:65532','command':['python3','-c','import time; time.sleep(86400)'],'volumes':[str(worker)+':/opt/a31/transport_worker.py:ro'],'networks':['lab'],'read_only':True,'tmpfs':['/tmp'],'cap_drop':['ALL'],'security_opt':['no-new-privileges:true']}}, 'networks':{'lab':{'driver':'bridge','internal':True,'enable_ipv4':True,'enable_ipv6':False,'driver_opts':{'com.docker.network.bridge.gateway_mode_ipv4':'isolated'}}}, 'volumes':{'dbdata':{},'attachments':{}}}
    for service in model['services'].values():service['logging']={'driver':'json-file','options':{'max-size':'20m','max-file':'2'}}
    put(root / 'compose.json', model)
    return credentials, model, config


def expected_mounts(runtime):
    return {'db':{('volume','dbdata','/var/lib/postgresql',False)},'app':{('bind',str(runtime/'probe-plugin'),'/usr/src/redmine/plugins/pulsegate_probe',True),('bind',str(runtime/'seed.rb'),'/run/a31/seed.rb',True),('volume','attachments','/usr/src/redmine/files',False)},'gateway':{('bind',str(runtime/'gateway.json'),'/etc/pulsegate/config.yaml',True)},'client':{('bind',str(runtime/'transport_worker.py'),'/opt/a31/transport_worker.py',True)}}


def validate_network_inspect(raw, marker, network_id, expected_ids):
    rows=json.loads(raw)
    require(isinstance(rows,list) and len(rows)==1 and isinstance(rows[0],dict),'ambiguous actual network inspect')
    row=rows[0]; require(row.get('Id')==network_id and row.get('Name')==marker+'_lab' and row.get('Driver')=='bridge' and row.get('Internal') is True and row.get('EnableIPv4') is True and row.get('EnableIPv6') is False and (row.get('Labels') or {}).get('com.docker.compose.project')==marker,'actual network identity/internal mismatch')
    require((row.get('Options') or {}).get('com.docker.network.bridge.gateway_mode_ipv4')=='isolated','actual network not isolated IPv4 mode')
    require(row['IPAM'].get('Driver')=='default','actual unexpected IPAM driver')
    config=row['IPAM']['Config'];require(len(config)==1 and not config[0].get('Gateway'),'actual isolated IPAM gateway present')
    subnet=ipaddress.IPv4Network(config[0]['Subnet'],strict=True);require(subnet.prefixlen>=16,'unexpected subnet')
    require(set((row.get('Containers') or {}))==set(expected_ids),'actual network membership mismatch')
    return {'name':row['Name'],'id':row['Id'],'internal':True,'driver':'bridge','ipv4_mode':'isolated','ipv6':False,'ipam_driver':'default','gateway_metadata_empty':True,'subnet':str(subnet),'project':marker,'exact_members':sorted(expected_ids)}


def validate_running(name, marker, runtime, network_id, subnet, mounts, networks, ports, *, bindings, publish_all, user=None, readonly=None, tmpfs=None, capdrop=None, security=None, privileged=None, devices=None, capadd=None, dns=None):
    require(set(networks)=={marker+'_lab'} and networks[marker+'_lab']['NetworkID']==network_id,'actual container joined wrong network')
    endpoint=networks[marker+'_lab']; net=ipaddress.IPv4Network(subnet);ip=ipaddress.IPv4Address(endpoint['IPAddress'])
    require(ip in net and ip not in (net.network_address,net.broadcast_address) and endpoint['IPPrefixLen']==net.prefixlen and not endpoint.get('Gateway') and not endpoint.get('IPv6Gateway') and not endpoint.get('GlobalIPv6Address'),'actual network endpoint address/gateway mismatch')
    if name=='app':require(marker+'.test' in (endpoint.get('Aliases') or []),'running app missing logical alias')
    expected={(kind,marker+'_'+source if kind=='volume' else source,target,ro) for kind,source,target,ro in expected_mounts(runtime)[name]}
    observed=[]; actual_tmpfs=[]
    for m in mounts:
        typ=m.get('Type');destination=m.get('Destination')
        if typ=='tmpfs':actual_tmpfs.append(destination);continue
        require(typ in ('volume','bind') and type(m.get('RW')) is bool,'invalid actual mount')
        observed.append((typ,m.get('Name') if typ=='volume' else m.get('Source'),destination,not m['RW']))
    require(len(observed)==len(expected) and set(observed)==expected,'actual container mount identity mismatch')
    require(not any(ports.values()) and not bindings and publish_all is False,'actual container has published port')
    require(privileged is False and not devices,'unexpected privileged/device mapping')
    if name in ('gateway','client'):
        expected_user='10001:10001' if name=='gateway' else '65532:65532'
        require(user==expected_user and readonly is True and set(tmpfs or {})=={'/tmp'} and all(x=='/tmp' for x in actual_tmpfs),'runtime uid/rootfs/tmpfs mismatch')
        require(any(x in (security or []) for x in ('no-new-privileges:true','no-new-privileges=true','no-new-privileges')) and not any(x in (security or []) for x in ('no-new-privileges:false','no-new-privileges=false')),'missing no-new-privileges')
        if name=='client':require(set(capdrop or [])=={'ALL'} and not capadd and not dns,'client capabilities or DNS override unsafe')
    else:require(not actual_tmpfs,'unexpected app/db tmpfs')
    return {'mounts':[{'type':x[0],'source':x[1],'target':x[2],'read_only':x[3]} for x in sorted(observed)],'network_name':marker+'_lab','network_id':network_id,'ip':str(ip),'published':{},'user':user,'read_only':readonly,'cap_drop':capdrop,'cap_add':capadd,'dns_override':dns,'no_default_gateway':True}


def validate_model(model, marker, gateway, runtime):
    require(model.get('name')==marker and set(model['services'])=={'app','db','gateway','client'},'wrong Compose model name/services')
    lab=model['networks']['lab'];require(set(model['networks'])=={'lab'} and lab.get('name')==marker+'_lab' and lab.get('driver')=='bridge' and lab.get('internal') is True and lab.get('enable_ipv4') is True and lab.get('enable_ipv6') is False and not lab.get('external') and lab.get('driver_opts',{}).get('com.docker.network.bridge.gateway_mode_ipv4')=='isolated','test network is not internal isolated bridge')
    ipam=lab.get('ipam') or {};require(ipam.get('driver','default')=='default' and not ipam.get('config') and not ipam.get('options'),'explicit or nondefault IPAM configuration prohibited')
    require(set(model['volumes'])=={'dbdata','attachments'} and all(v.get('name')==marker+'_'+name and not v.get('external') for name,v in model['volumes'].items()),'unexpected external volumes')
    mounts=expected_mounts(runtime)
    for name,img in [('db',POSTGRES),('app',REDMINE),('gateway',gateway),('client',PYTHON_IMAGE)]:
        service=model['services'][name]
        require(service['image']==img and service['pull_policy']=='never' and set(service['networks'])=={'lab'},'unexpected Compose service/network/image')
        require(service.get('logging',{}).get('driver')=='json-file','non-local container log driver')
        require(not any(service.get(x) for x in ('privileged','network_mode','container_name','cap_add','devices','dns','ports','external_links')),'unsafe or published Compose service')
        volumes=service.get('volumes',[]);observed={(x['type'],x['source'],x['target'],bool(x.get('read_only'))) for x in volumes}
        require(len(volumes)==len(mounts[name]) and observed==mounts[name],'unexpected or unsafe service mount')
        if name=='client':
            require(service.get('platform')=='linux/amd64' and service.get('user')=='65532:65532' and service.get('read_only') is True and set(service.get('cap_drop',[]))=={'ALL'} and 'no-new-privileges:true' in service.get('security_opt',[]) and not service.get('environment') and not service.get('env_file') and service.get('command')==['python3','-c','import time; time.sleep(86400)'],'unsafe client configuration')
    require(marker+'.test' in model['services']['app']['networks']['lab'].get('aliases',[]),'wrong app authority alias')


SEED_PHASES = ('entry','runtime_identity','rails_key_contract','fresh_db','default_data','input','settings_write_readback','manager_workflow','viewer_role','project','writer_user','writer_membership','writer_verify','viewer_user','viewer_membership','viewer_verify','seed_issue','visibility_metadata','complete')
SEED_CODES = {'runtime_identity':{'RUNTIME_VERSION_MISMATCH'},'rails_key_contract':{'SECRET_KEY_CONTRACT'},'fresh_db':{'FRESH_DB_REQUIRED'},'default_data':{'DEFAULT_DATA_PARTIAL'},'input':{'INPUT_SHAPE','INPUT_MARKER','INPUT_AUTHORITY'},'settings_write_readback':{'SETTINGS_READBACK'},'manager_workflow':{'MANAGER_PRIVILEGES','WORKFLOW_ENDPOINTS','WORKFLOW_TRANSITION'},'writer_verify':{'USER_IDENTITY'},'viewer_verify':{'USER_IDENTITY'},'visibility_metadata':{'PROJECT_VISIBILITY'}}
SEED_CLASSES = {'ActiveRecord::RecordInvalid','ActiveRecord::RecordNotFound','ActiveRecord::RecordNotUnique','ActiveRecord::StatementInvalid','ActiveRecord::ConnectionNotEstablished','ActiveRecord::UnknownAttributeError','ArgumentError','NameError','NoMethodError','TypeError','JSON::ParserError','RuntimeError','KeyError','OtherError'}
KEY_PROOF_KEYS={'present','length_hex_128','effective_matches','alias_absent'}


def strict_json(text):
    def pairs(rows):
        out={}
        for key,value in rows:
            if key in out:raise ValueError('duplicate object key')
            out[key]=value
        return out
    return json.loads(text,object_pairs_hook=pairs)


def validate_seed_metadata(raw,marker):
    data=strict_json(raw)
    keys={'marker','project_id','project_identifier','writer_id','writer_login','viewer_id','viewer_login','tracker_id','open_status_id','closed_status_id','seed_id','redmine_version','redmine_full_version'}
    if not isinstance(data,dict) or set(data)!=keys or not all(type(data[k]) is int and data[k]>0 for k in keys if k.endswith('_id')):
        raise ValueError('invalid seed metadata schema')
    if not re.fullmatch(r'a31-[a-f0-9]{16}',marker) or data['marker']!=marker or data['project_identifier']!=marker or data['redmine_version']!='6.1.7' or data['redmine_full_version']!='6.1.7.stable' or data['writer_login']!=marker+'-writer' or data['viewer_login']!=marker+'-viewer':
        raise ValueError('invalid seed metadata identity or version')
    return {k:data[k] for k in sorted(keys)}


def parse_seed_diagnostics(stdout,stderr,rc,marker):
    # Raw streams are in memory only. Retain strictly allowlisted enums and
    # booleans, never raw lines, values, SQL, credentials, stack traces/messages.
    events=[];key_proof=None;metadata=None;metadata_count=0;index=0;entered=False;terminal=False;invalid=False
    for line in stdout.splitlines():
        try:
            if line.startswith('A31_SEED_DIAG '):
                if len(line)>1024 or terminal or index>=len(SEED_PHASES):raise ValueError()
                row=strict_json(line[len('A31_SEED_DIAG '):]);phase=SEED_PHASES[index]
                if not isinstance(row,dict) or row.get('phase')!=phase:raise ValueError()
                event=row.get('event')
                if event=='entry':
                    if entered or set(row)!={'phase','event'}:raise ValueError()
                    entered=True
                elif event=='success':
                    if not entered or set(row)!={'phase','event'}:raise ValueError()
                    if phase=='rails_key_contract' and (key_proof is None or not all(key_proof.values())):raise ValueError()
                    if phase=='complete' and metadata_count!=1:raise ValueError()
                    entered=False;index+=1
                elif event=='error':
                    if not entered or set(row)!={'phase','event','error_class','error_code'}:raise ValueError()
                    cls,code=row['error_class'],row['error_code']
                    if not isinstance(cls,str) or not isinstance(code,str):raise ValueError()
                    if cls=='SeedGate':
                        if code not in SEED_CODES.get(phase,set()):raise ValueError()
                    elif cls not in SEED_CLASSES or code!='STAGE_EXCEPTION':raise ValueError()
                    terminal=True
                else:raise ValueError()
                # Reconstruct fields explicitly instead of serializing untrusted rows.
                safe={'phase':phase,'event':event}
                if event=='error':safe.update(error_class=cls,error_code=code)
                events.append(safe)
            elif line.startswith('A31_KEY_PROOF '):
                if len(line)>512 or terminal or not entered or index>=len(SEED_PHASES) or SEED_PHASES[index]!='rails_key_contract' or key_proof is not None:raise ValueError()
                row=strict_json(line[len('A31_KEY_PROOF '):])
                if not isinstance(row,dict) or set(row)!=KEY_PROOF_KEYS or not all(type(row[k]) is bool for k in row):raise ValueError()
                key_proof={k:row[k] for k in sorted(KEY_PROOF_KEYS)}
            elif line.startswith('A31_SEED '):
                if len(line)>4096 or terminal or not entered or index>=len(SEED_PHASES) or SEED_PHASES[index]!='complete' or metadata_count:raise ValueError()
                metadata_count=1;metadata=line[len('A31_SEED '):]
        except (ValueError,TypeError,KeyError,IndexError):
            invalid=True;break
    complete=not invalid and not terminal and not entered and index==len(SEED_PHASES) and metadata_count==1 and key_proof is not None and all(key_proof.values()) and rc==0
    validated=None
    if complete:
        try: validated=validate_seed_metadata(metadata,marker)
        except (ValueError,TypeError,KeyError): invalid=True;complete=False
    if invalid:classification='invalid_or_forged_controlled_receipt'
    elif complete:classification='controlled_seed_success'
    elif not events:classification='before_seed_entry_or_unclassified'
    elif terminal and rc!=0:classification='controlled_seed_stage_error'
    elif rc==0:classification='incomplete_controlled_receipt_on_zero_exit'
    else:classification='nonzero_with_partial_controlled_stages'
    # Exact official Rails source signature only. Classify a hint, not a
    # proven boot cause, and never archive the raw stderr.
    hint=None
    if classification=='before_seed_entry_or_unclassified' and rc!=0 and "Missing `secret_key_base` for 'production' environment" in stderr:
        hint='RAILS_BOOT_MISSING_SECRET_KEY_BASE_SIGNATURE'
    receipt={'command_rc':rc,'classification':classification,'controlled_success':complete,'events':events,'key_proof_booleans':key_proof,'fixed_boot_hint':hint,'raw_streams_archived':False,'partial_write_state_unknown':not complete}
    return receipt,validated if complete else None


def persisted_form_field_checks(form,row):
    # Fixed field keys and safe counts/booleans only. Preserve the previous
    # gate: one value exactly equal to the independent SQL expectation.
    expected={'issue[subject]':row['subject'],'issue[description]':row['description'],'issue[status_id]':str(row['status_id'])}
    result={}
    for name,value in expected.items():
        observed=[v for k,v in form.pairs if k==name]
        result[name]={'count':len(observed),'exact_match':len(observed)==1 and observed[0]==value}
    return result


STOP_CONNECT_NS=5_000_000_000
STOP_MARGIN_NS=500_000_000
STOP_WORKER_NS=15_000_000_000
STOP_ALLOWED_CODES={'CONNECT_TIMEOUT','CONNECTION_REFUSED','HOST_UNREACHABLE','NETWORK_UNREACHABLE'}


def stopped_probe_projection(reply):
    keys={'kind','phase','error_code','exception_type','worker_elapsed_ns','phase_elapsed_ns','worker_budget_ns','connect_timeout_ns','remaining_at_connect_ns','isolated_routes_verified','peer_verified','request_sent','http_status'}
    kinds={'connect_error','policy_error','deadline_error','read_or_protocol_error','http_response'}
    codes=STOP_ALLOWED_CODES|{'INSUFFICIENT_CONNECT_MARGIN','OTHER_CONNECT_OS_ERROR','CONNECTED_HTTP_RESPONSE','ABSOLUTE_WORKER_DEADLINE','READ_OR_PROTOCOL_ERROR','POLICY_OR_PEER_ERROR'}
    classes={'TimeoutError','ConnectionRefusedError','OSError','WorkerDeadline','OtherError','None'}
    phases={'policy','connect','peer','write','read'}
    require(isinstance(reply,dict) and set(reply)==keys,'invalid stopped-probe receipt schema')
    require(reply['kind'] in kinds and reply['phase'] in phases and reply['error_code'] in codes and reply['exception_type'] in classes,'invalid stopped-probe category')
    timing=('worker_elapsed_ns','phase_elapsed_ns','worker_budget_ns','connect_timeout_ns','remaining_at_connect_ns')
    require(all(type(reply[k]) is int and 0<=reply[k]<=STOP_WORKER_NS+2_000_000_000 for k in timing),'invalid stopped-probe timing')
    require(reply['connect_timeout_ns']==STOP_CONNECT_NS and 0<reply['worker_budget_ns']<=STOP_WORKER_NS and reply['phase_elapsed_ns']<=reply['worker_elapsed_ns'] and reply['remaining_at_connect_ns']<=reply['worker_budget_ns'],'invalid stopped-probe time bounds')
    require(all(type(reply[k]) is bool for k in ('isolated_routes_verified','peer_verified','request_sent')),'invalid stopped-probe booleans')
    require((reply['kind']=='http_response' and type(reply['http_status']) is int and 100<=reply['http_status']<=599) or (reply['kind']!='http_response' and reply['http_status'] is None),'invalid stopped-probe HTTP status')
    return {k:reply[k] for k in sorted(keys)}


def stopped_probe_pass(receipt):
    allowed={'CONNECT_TIMEOUT':{'TimeoutError','OSError'},'CONNECTION_REFUSED':{'ConnectionRefusedError','OSError'},'HOST_UNREACHABLE':{'OSError'},'NETWORK_UNREACHABLE':{'OSError'}}
    return (receipt['kind']=='connect_error' and receipt['phase']=='connect' and receipt['error_code'] in allowed
            and receipt['exception_type'] in allowed[receipt['error_code']] and receipt['isolated_routes_verified']
            and not receipt['peer_verified'] and not receipt['request_sent'] and receipt['http_status'] is None
            and 0<receipt['phase_elapsed_ns']<=STOP_CONNECT_NS+STOP_MARGIN_NS
            and receipt['remaining_at_connect_ns']>STOP_CONNECT_NS+STOP_MARGIN_NS
            and receipt['phase_elapsed_ns']<receipt['remaining_at_connect_ns']
            and 0<receipt['worker_elapsed_ns']<receipt['worker_budget_ns'])


def exact_network_peers(raw,marker,network_id,expected,excluded_ip=None):
    projection=validate_network_inspect(raw,marker,network_id,expected)
    row=json.loads(raw)[0];subnet=ipaddress.IPv4Network(projection['subnet'])
    actual={}
    for cid,endpoint in (row.get('Containers') or {}).items():
        address=ipaddress.IPv4Interface(endpoint['IPv4Address'])
        require(address.network==subnet and not endpoint.get('IPv6Address'),'owned network peer address mismatch')
        actual[cid]=str(address.ip)
    require(actual==expected and len(set(actual.values()))==len(actual) and (excluded_ip is None or excluded_ip not in actual.values()),'owned peer identity or stopped address changed')
    return dict(projection,peer_ips=actual,stopped_ip_unclaimed=excluded_ip is not None)


def gateway_log_byid(gateway):
    byid={}
    for line in gateway.splitlines():
        try:entry=json.loads(line[line.index('{'):])
        except (ValueError,TypeError):continue
        if isinstance(entry,dict) and isinstance(entry.get('request_id'),str):byid.setdefault(entry['request_id'],[]).append(entry)
    return byid


def safe_gateway_match(byid,event,authority,outcome):
    matches=byid.get(event['request_id'],[])
    require(len(matches)==1,'gateway missing/duplicate request ID')
    k=matches[0]
    upstream=k.get('upstream')
    if outcome in ('no_healthy_upstream','circuit_open'):upstreams={''}
    elif outcome=='timeout':upstreams={'',authority}
    else:upstreams={authority}
    require(k.get('method')==event['method'] and k.get('target')==event['path'] and type(k.get('status')) is int and k['status']==event['status'] and k.get('outcome')==outcome and upstream in upstreams,'gateway request evidence mismatch')
    require(all(type(k.get(key)) is int and k[key]>=0 for key in ('bytes_in','bytes_out')),'gateway byte counters invalid')
    return {key:k[key] for key in ('method','target','status','upstream','outcome','bytes_in','bytes_out')}


def app_log_events(app,rid):
    starts=[];ends=[]
    for line in app.splitlines():
        if '['+rid+']' not in line:continue
        m=re.search(r'Started ([A-Z]+) "([^"\r\n]+)"',line)
        if m:starts.append((m[1],url.urlsplit(m[2]).path))
        m=re.search(r'Completed ([0-9]{3}) ',line)
        if m:ends.append(int(m[1]))
    return starts,ends


def validate_new_log_ids(events):
    ids=[e['request_id'] for e in events if e['request_id'] is not None]
    require(len(ids)==len(set(ids)) and all(isinstance(rid,str) and re.fullmatch(r'[A-Za-z0-9._-]{1,128}',rid) for rid in ids),'new request ID missing/duplicate')
    require(all(e.get('request_id') is not None or (e['mode']=='direct' and e.get('static_asset')) for e in events),'request ID unexpectedly absent')


def correlate_new_reads(expected,app,gateway,authority):
    require(bool(expected),'no new read events')
    validate_new_log_ids(expected);byid=gateway_log_byid(gateway);receipts=[]
    for e in expected:
        rid=e['request_id']
        require(e['mode'] in ('direct','proxy') and (e['method']=='GET' or (e['method']=='POST' and e['path']=='/login')),'unexpected read-supplement request')
        if e.get('static_asset'):
            require(e['method']=='GET' and e['status']==200,'static read event mismatch')
            receipt={'request_id':rid,'mode':e['mode'],'path':e['path'],'status':e['status'],'body_sha256':e['body_sha256'],'static_asset':True,'app_controller_log_required':False}
        else:
            starts,ends=app_log_events(app,rid)
            require(starts==[(e['method'],e['path'])] and ends==[e['status']],'app request-id/method/path/status correlation missing')
            receipt={'request_id':rid,'mode':e['mode'],'app_method':e['method'],'path':e['path'],'status':e['status']}
        if e['mode']=='proxy':receipt['gateway']=safe_gateway_match(byid,e,authority,'complete')
        receipts.append(receipt)
    return receipts


def correlate_stopped_gateway(event,body,content_type,app,gateway,authority):
    require(event['mode']=='proxy' and event['method']=='GET' and event['path']=='/login' and content_type=='text/plain','invalid stopped gateway HTTP response')
    validate_new_log_ids([event])
    require(event['body_bytes']==len(body) and event['body_sha256']==hashlib.sha256(body).hexdigest(),'stopped gateway body receipt mismatch')
    combos={(502,b'bad gateway\n'):('connect_failure','dns_failure'),(504,b'gateway timeout\n'):('timeout',),(503,b'no healthy upstream\n'):('no_healthy_upstream',),(503,b'upstream circuit is open\n'):('circuit_open',)}
    expected=combos.get((event['status'],body))
    require(expected is not None,'unexpected stopped gateway status/body')
    byid=gateway_log_byid(gateway);matches=byid.get(event['request_id'],[])
    require(len(matches)==1 and matches[0].get('outcome') in expected,'stopped gateway outcome evidence mismatch')
    outcome=matches[0]['outcome']
    starts,ends=app_log_events(app,event['request_id'])
    require(not starts and not ends,'stopped app unexpectedly logged gateway request')
    return {'request_id':event['request_id'],'path':event['path'],'status':event['status'],'body_sha256':event['body_sha256'],'body_bytes':event['body_bytes'],'exact_error_body':True,'outcome':outcome,'no_healthy_upstream_observed':outcome=='no_healthy_upstream','app_started_or_completed':False,'gateway':safe_gateway_match(byid,event,authority,outcome)}


class Run:
    def __init__(self, args, manifest):
        self.marker = 'a31-' + secrets.token_hex(8)
        self.gateway = 'pulsegate-a31:' + self.marker
        self.result = args.result.resolve()
        self.result.mkdir(mode=0o700, parents=False, exist_ok=False)
        self.runtime = self.result.parent / (self.marker+'-private-runtime')
        self.creds,self.model,self.config = create_runtime(self.runtime,self.marker,self.gateway)
        self.env = {'PATH':os.environ['PATH'], 'HOME':str(self.runtime), 'DOCKER_HOST':args.docker_host, 'DOCKER_CONFIG':str(self.runtime/'docker-config'), 'LANG':'C.UTF-8'}
        self.docker = args.docker
        if args.compose_plugin:
            path=Path(args.compose_plugin);require(path.is_absolute() and path.is_file(), 'invalid explicit Compose plugin')
            plugins=self.runtime/'docker-config'/'cli-plugins';plugins.mkdir()
            (plugins/'docker-compose').symlink_to(path)
        self.compose = [self.docker,'compose','--project-directory',str(self.runtime),'--project-name',self.marker,'-f',str(self.runtime/'compose.json')]
        self.journal=[]; self.events=[]; self.phase="preflight"; self.owned=False; self.daemon_id=None; self.started=time.monotonic(); self.absolute_deadline=self.started+args.budget_seconds; self.deadline=self.absolute_deadline-180; self.cleaning=False; self.static_reference=None; self.build_uncertain=False; self.db_cid=None; self.db_identity_verified=False; self.initial_owned_names=None; self.isolation_violation=False; self.endpoints=None; self.client_cid=None; self.network_id=None; self.subnet=None; self.running_ids={}; self.transport_receipts=[]; self.issue_form_checks=[]
        put(self.result/'identity.json', {'base':BASE,'tree':TREE,'source_archive_sha256':SOURCE_SHA,'stage':manifest,'project':self.marker,'logical_origin':'http://'+self.creds['authority'], 'requested_images':[REDMINE,POSTGRES,PYTHON_IMAGE], 'scope':'recovery-only new in-network login/read/API/asset/log supplement; no issue CRUD, V9 historical correlation and full A3.1 pending'})
        put(self.result/'gateway.json', self.config)

    def cmd(self, argv, gate, *, timeout=60, ok=True, private_input=None):
        # No args containing passwords, no stdout/stderr of potentially sensitive commands in evidence.
        start=time.monotonic_ns()
        require(self.deadline>time.monotonic(), "execution/cleanup deadline reached")
        timeout=min(timeout,max(1,self.deadline-time.monotonic()))
        try:
            p=subprocess.run(argv, env=self.env, cwd=self.runtime, **({"stdin":subprocess.DEVNULL} if private_input is None else {"input":private_input}), capture_output=True, text=True, timeout=timeout)
        except (subprocess.TimeoutExpired,DeadlineExceeded,InterruptedError) as exc:
            if gate=='build-exact-gateway':self.build_uncertain=True
            self.journal.append({'gate':gate,'status':'interrupted-or-timeout','exception_type':type(exc).__name__,'timeout_s':timeout,'not_after_unix_ns':time.time_ns()+int(min(timeout,max(0,self.deadline-time.monotonic()))*1e9)});self.flush()
            raise GateError(gate+' interrupted/timed out') from None
        self.journal.append({'gate':gate,'rc':p.returncode,'elapsed_ns':time.monotonic_ns()-start});self.flush()
        if ok: require(p.returncode==0, gate+' exit nonzero')
        return p

    def dc(self, args, gate, **kw):
        return self.cmd([self.docker,*args],gate,**kw)

    def cc(self, args, gate, **kw):
        return self.cmd([*self.compose,*args],gate,**kw)

    def flush(self):
        put(self.result/'command-gates.json',self.journal)
        put(self.result/'http-events.json',self.events)

    def record(self,row):
        self.events.append(dict(row,phase=self.phase));self.flush()

    def resources(self):
        result={}
        for name,command in [('containers',['ps','-aq','--no-trunc']),('networks',['network','ls','-q','--no-trunc']),('volumes',['volume','ls','-q'])]:
            p=self.dc([*command,'--filter','label=com.docker.compose.project='+self.marker], 'inventory-'+name)
            result[name]=p.stdout.split()
        return result

    def ownership(self, *, initial=False):
        inv=self.resources()
        expected={'containers':{self.marker+'-'+n+'-1' for n in ('app','db','gateway','client')},'networks':{self.marker+'_lab'},'volumes':{self.marker+'_dbdata',self.marker+'_attachments'}}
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

    def configuration(self):
        data=json.loads(self.cc(['config','--format','json'],'compose-config').stdout)
        validate_model(data,self.marker,self.gateway,self.runtime)
        # Persist only the normalized non-secret isolation projection, not expanded env.
        put(self.result/'compose-isolation.json', {'project':data['name'],'services':{k:{'image':v['image'],'ports':v.get('ports',[]),'networks':list(v['networks']),'pull_policy':v['pull_policy']} for k,v in data['services'].items()},'networks':data['networks'],'volume_names':sorted(data['volumes'])})

    def preflight(self):
        self.daemon_id=self.dc(['info','--format','{{.ID}}'],'daemon-identity').stdout.strip()
        require(bool(self.daemon_id),'daemon identity missing')
        self.ownership(initial=True)
        self.owned=True
        # Unique locally tagged build, do not pull or overwrite user's images/tags.
        versions=self.dc(['version','--format','{{.Client.Version}} {{.Server.Version}}'],'docker-version').stdout.strip().split()
        compose_version=self.cc(['version'],'compose-version').stdout.strip()
        require(len(versions)==2 and versions[1]=='29.1.3' and compose_version.startswith('Docker Compose version 2.40.3'),'Docker isolated-mode target version mismatch')
        put(self.result/'docker-versions.json',{'client':versions[0],'server':versions[1],'compose':compose_version})
        for image in (REDMINE,POSTGRES,PYTHON_IMAGE):
            self.dc(['pull',image],'pull-'+image.split('@')[0],timeout=300)
        tmp=self.runtime/'source';tmp.mkdir()
        with tarfile.open(HERE/'source.tar','r:') as tar:
            for m in tar.getmembers():
                p=PurePosixPath(m.name)
                require(not p.is_absolute() and '..' not in p.parts and (m.isdir() or m.isfile()),'source archive unsafe')
            tar.extractall(tmp)
        self.dc(['build','--target','runtime','--build-arg','PULSEGATE_ENABLE_REDIS=OFF','--label','org.opencontainers.image.revision='+BASE,'--tag',self.gateway,str(tmp)],'build-exact-gateway',timeout=1200)
        images={}
        for image in (REDMINE,POSTGRES,PYTHON_IMAGE,self.gateway):
            raw=json.loads(self.dc(['image','inspect',image],'image-metadata').stdout)
            require(len(raw)==1,'ambiguous image inspect')
            item=raw[0]; images[image]={k:item[k] for k in ('Id','RepoDigests','Os','Architecture')}
            require(item['Os']=='linux' and item['Architecture'] in ('amd64','arm64') and (image!=PYTHON_IMAGE or item['Architecture']=='amd64'),'unexpected image platform')
            if '@' in image: require(any(d.endswith(image.split('@')[1]) for d in item.get('RepoDigests',[])),'pinned image digest not recorded')
            else: require(item['Config'].get('Labels',{}).get('org.opencontainers.image.revision')==BASE, 'gateway image revision mismatch')
        put(self.result/'images.json',images)
        self.cc(['run','--rm','--no-deps','gateway','--check-config','/etc/pulsegate/config.yaml'],'gateway-check-config')
        self.cc(['up','-d','db','app','gateway','client'],'start-disposable-project',timeout=300)
        owned_names=self.ownership();self.initial_owned_names=owned_names;put(self.result/'owned-names.json',owned_names)
        active=self.resources();require(len(active['containers'])==4 and len(active['networks'])==1 and len(active['volumes'])==2,'unexpected running resource count')
        put(self.result/'owned-resources.json',active)
        running={}
        network_name=self.marker+'_lab'; network_id=owned_names['networks'][network_name]
        try:
            network=self.dc(['network','inspect',network_name],'running-network-inspect').stdout
            projection=validate_network_inspect(network,self.marker,network_id,active['containers']);self.network_id=network_id;self.subnet=projection['subnet']
            put(self.result/'running-network.json',projection)
        except Exception:
            self.isolation_violation=True;raise
        for name,expected_image in [('db',POSTGRES),('app',REDMINE),('gateway',self.gateway),('client',PYTHON_IMAGE)]:
            ids=self.cc(['ps','-q',name],'container-id-'+name).stdout.split()
            require(len(ids)==1 and sum(x.startswith(ids[0]) for x in active['containers'])==1,'container identity mismatch')
            cid=next(x for x in active['containers'] if x.startswith(ids[0]))
            require(self.dc(['inspect','--format','{{.Id}}',ids[0]],'exact-container-id-'+name).stdout.strip()==cid,'full container identity mismatch')
            ids=[cid]
            image_id=self.dc(['inspect','--format','{{.Image}}',ids[0]],'container-image-'+name).stdout.strip()
            require(image_id==images[expected_image]['Id'],'running image differs from pinned artifact')
            driver=self.dc(['inspect','--format','{{.HostConfig.LogConfig.Type}}',ids[0]],'container-log-driver-'+name).stdout.strip()
            require(driver=='json-file','unexpected remote container log driver')
            def projection(field):
                return json.loads(self.dc(['inspect','--format','{{json '+field+'}}',ids[0]],'running-'+name+'-'+field).stdout)
            try:
                actual=validate_running(name,self.marker,self.runtime,network_id,self.subnet,projection('.Mounts'),projection('.NetworkSettings.Networks'),projection('.NetworkSettings.Ports') or {},bindings=projection('.HostConfig.PortBindings'),publish_all=projection('.HostConfig.PublishAllPorts'),user=projection('.Config.User'),readonly=projection('.HostConfig.ReadonlyRootfs'),tmpfs=projection('.HostConfig.Tmpfs'),capdrop=projection('.HostConfig.CapDrop'),security=projection('.HostConfig.SecurityOpt'),privileged=projection('.HostConfig.Privileged'),devices=projection('.HostConfig.Devices'),capadd=projection('.HostConfig.CapAdd'),dns=projection('.HostConfig.Dns'))
            except Exception:
                self.isolation_violation=True;raise
            running[name]={'container_id':ids[0],'image_id':image_id,'log_driver':driver,'isolated_runtime':actual}
            self.running_ids[name]=ids[0]
            if name=='db':self.db_cid=ids[0]
            if name=='client':self.client_cid=ids[0]
        require(len({item['isolated_runtime']['ip'] for item in running.values()})==4,'duplicate internal endpoint IP')
        self.endpoints={'direct':{'ip':running['app']['isolated_runtime']['ip'],'port':3000},'proxy':{'ip':running['gateway']['isolated_runtime']['ip'],'port':8080}}
        version_python=self.dc(['exec','--user','65532:65532',self.client_cid,'python3','--version'],'client-python-version').stdout.strip()
        require(version_python=='Python '+PYTHON_VERSION,'client runtime version changed')
        binary=self.cc(['exec','-T','gateway','sha256sum','/usr/local/bin/pulsegate'],'gateway-binary-sha').stdout.strip().split()
        require(len(binary)==2 and re.fullmatch('[a-f0-9]{64}',binary[0]) and binary[1]=='/usr/local/bin/pulsegate','gateway binary hash missing')
        version=self.cc(['exec','-T','gateway','pulsegate','--version'],'gateway-version').stdout.strip()
        require(version=='1.0.0','unexpected gateway runtime version')
        self.initial_running=running;self.initial_gateway_binary=binary[0]
        put(self.result/'running-artifacts.json',{'containers':running,'gateway_binary_sha256':binary[0],'gateway_version':version,'build_arg':'PULSEGATE_ENABLE_REDIS=OFF','client_python_version':version_python,'actual_http_endpoints':self.endpoints})

    def service_cid(self, name, gate):
        ids=self.cc(['ps','-q',name],gate+'-ps').stdout.split();require(len(ids)==1,'service identity missing')
        full=self.dc(['inspect','--format','{{.Id}}',ids[0]],gate+'-full-id').stdout.strip()
        require(full==self.running_ids[name] and re.fullmatch('[a-f0-9]{64}',full) is not None,'service full CID changed')
        return full

    def client(self, mode):
        require(self.endpoints and self.client_cid,'worker transport not initialized')
        ep=self.endpoints[mode]
        return Client(self.creds['authority'],ep['port'],mode,self.record,self.deadline,dial_host=ep['ip'],transport=self.transport)

    def verify_worker_topology(self, phase):
        require(self.service_cid('client','topology-worker-identity')==self.client_cid,'worker container identity changed')
        request={'kind':'topology','authority':self.creds['authority'],'endpoints':self.endpoints,'subnet':self.subnet,'not_after_unix_ns':time.time_ns()+int(min(15,max(0,self.deadline-time.monotonic()))*1e9)}
        raw=self.dc(['exec','-i','--user','65532:65532',self.client_cid,'python3','-B','/opt/a31/transport_worker.py'],'worker-topology-'+phase,timeout=20,private_input=json.dumps(request)).stdout
        reply=json.loads(raw);expected={'kind':'topology_ok','dns_peers':{mode:[ep['ip']] for mode,ep in self.endpoints.items()},'no_default_routes':True,'isolated_routes_verified':True}
        require(reply==expected,'actual worker DNS/route topology mismatch')
        put(self.result/('worker-topology-'+phase+'.json'),expected)

    def transport(self,mode,method,target,headers,body,timeout):
        # Host alone provides Docker control; only the narrow reviewed worker
        # inside the isolated network receives private request bytes via stdin.
        require(method in ('GET','HEAD') or (method=='POST' and target=='/login'),'read-only supplement prohibits issue writes')
        require(self.service_cid('client','worker-identity')==self.client_cid,'worker container identity changed')
        request={'mode':mode,'authority':self.creds['authority'],'endpoints':self.endpoints,'subnet':self.subnet,'method':method,'target':target,'headers':headers,'body_b64':base64.b64encode(body).decode('ascii') if body is not None else None,'timeout_s':timeout,'not_after_unix_ns':time.time_ns()+int(min(timeout,max(0,self.deadline-time.monotonic()))*1e9)}
        raw=self.dc(['exec','-i','--user','65532:65532',self.client_cid,'python3','-B','/opt/a31/transport_worker.py'],'worker-http-'+mode,timeout=min(timeout+4,max(1,self.deadline-time.monotonic())),private_input=json.dumps(request)).stdout
        require(len(raw)<=12*1024*1024,'worker response envelope too large')
        try:reply=json.loads(raw)
        except ValueError:raise GateError('invalid worker response JSON') from None
        require(isinstance(reply,dict) and reply.get('kind') in ('ok','connect_error','read_or_protocol_error','policy_error','deadline_error'),'invalid worker response category')
        receipt={'mode':mode,'method':method,'path':url.urlsplit(target).path,'kind':reply['kind']}
        if reply['kind']=='ok':
            receipt['actual_peer_verified']=reply.get('peer')==[self.endpoints[mode]['ip'],self.endpoints[mode]['port']]
            receipt['no_default_routes']=reply.get('no_default_routes') is True
            receipt['isolated_routes_verified']=reply.get('isolated_routes_verified') is True
        if reply['kind']!='ok':
            require(isinstance(reply.get('exception_type'),str) and re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,63}',reply['exception_type']) is not None,'invalid worker error class')
            receipt['exception_type']=reply['exception_type']
        self.transport_receipts.append(receipt);put(self.result/'transport-receipts.json',self.transport_receipts)
        return reply

    def recheck_app_after_restart(self):
        require(self.dc(['info','--format','{{.ID}}'],'restart-daemon-identity').stdout.strip()==self.daemon_id and self.ownership()==self.initial_owned_names,'owned restart identity changed')
        self.cleanup_references(self.initial_owned_names)
        running={}
        for name in ('db','app','gateway','client'):
            c=self.service_cid(name,'restart-'+name+'-identity')
            require(self.dc(['inspect','--format','{{json .State.Running}}',c],'restart-'+name+'-running').stdout.strip()=='true','owned service not running after restart')
            image=self.dc(['inspect','--format','{{.Image}}',c],'restart-'+name+'-image').stdout.strip()
            require(image==self.initial_running[name]['image_id'],'restarted image changed')
            driver=self.dc(['inspect','--format','{{.HostConfig.LogConfig.Type}}',c],'restart-'+name+'-log-driver').stdout.strip()
            require(driver=='json-file','restart log driver changed')
            def projection(field):return json.loads(self.dc(['inspect','--format','{{json '+field+'}}',c],'restart-'+name+'-'+field).stdout)
            try:a=validate_running(name,self.marker,self.runtime,self.network_id,self.subnet,projection('.Mounts'),projection('.NetworkSettings.Networks'),projection('.NetworkSettings.Ports') or {},bindings=projection('.HostConfig.PortBindings'),publish_all=projection('.HostConfig.PublishAllPorts'),user=projection('.Config.User'),readonly=projection('.HostConfig.ReadonlyRootfs'),tmpfs=projection('.HostConfig.Tmpfs'),capdrop=projection('.HostConfig.CapDrop'),security=projection('.HostConfig.SecurityOpt'),privileged=projection('.HostConfig.Privileged'),devices=projection('.HostConfig.Devices'),capadd=projection('.HostConfig.CapAdd'),dns=projection('.HostConfig.Dns'))
            except Exception:self.isolation_violation=True;raise
            if name!='app':require(a['ip']==self.initial_running[name]['isolated_runtime']['ip'],'other owned peer IP changed')
            running[name]={'container_id':c,'image_id':image,'log_driver':driver,'isolated_runtime':a}
        require(len({v['isolated_runtime']['ip'] for v in running.values()})==4,'duplicate owned restart IP')
        expected={v['container_id']:v['isolated_runtime']['ip'] for v in running.values()}
        raw=self.dc(['network','inspect',self.network_id],'restart-network-exact').stdout
        try:network=exact_network_peers(raw,self.marker,self.network_id,expected)
        except Exception:self.isolation_violation=True;raise
        require(network['subnet']==self.subnet,'restart subnet changed')
        self.endpoints['direct']['ip']=running['app']['isolated_runtime']['ip']
        binary=self.dc(['exec',self.running_ids['gateway'],'sha256sum','/usr/local/bin/pulsegate'],'restart-gateway-binary-sha').stdout.strip().split()
        require(binary==[self.initial_gateway_binary,'/usr/local/bin/pulsegate'],'gateway binary changed during restart')
        require(self.dc(['exec',self.running_ids['gateway'],'pulsegate','--version'],'restart-gateway-version').stdout.strip()=='1.0.0','gateway version changed')
        require(self.dc(['exec','--user','65532:65532',self.client_cid,'python3','--version'],'restart-python-version').stdout.strip()=='Python '+PYTHON_VERSION,'client version changed')
        version=self.sql('SHOW server_version','restart-postgres-version');require(re.fullmatch(r'18\.7(?:\s.*)?',version) is not None,'restart PostgreSQL version changed')
        put(self.result/'restart-artifacts.json',{'containers':running,'network':network,'same_app_cid':True,'gateway_binary_sha256':binary[0],'gateway_version':'1.0.0','postgres_version':version,'python_version':PYTHON_VERSION})

    def seed(self):
        # Syntax/access gate only within this approved disposable app, before
        # any credential-bearing seed invocation; no extra container.
        app_cid=self.running_ids['app']
        require(re.fullmatch(r'[0-9a-f]{64}',app_cid) is not None and self.service_cid('app','seed-syntax-app-identity')==app_cid,'seed app identity changed before syntax gate')
        ruby=self.dc(['exec','--user','redmine',app_cid,'ruby','-c','/run/a31/seed.rb'],'seed-ruby-syntax',ok=False,timeout=15)
        syntax_ok=ruby.returncode==0 and ruby.stdout.strip()=='Syntax OK'
        put(self.result/'seed-ruby-syntax.json',{'rc':ruby.returncode,'syntax_ok':syntax_ok,'raw_streams_archived':False})
        require(syntax_ok,'seed Ruby syntax/access gate failed')
        require(self.service_cid('app','seed-once-app-identity')==app_cid,'seed app identity changed before seed')
        try:
            proc=self.dc(['exec','-i','--user','redmine',app_cid,'bundle','exec','rails','runner','-e','production','/run/a31/seed.rb'],'seed-once',timeout=180,ok=False,private_input=json.dumps(self.creds))
        except GateError:
            put(self.result/'seed-diagnostics.json',{'classification':'seed_command_interrupted_or_timeout','controlled_success':False,'raw_streams_archived':False,'partial_write_state_unknown':True})
            raise
        receipt,metadata=parse_seed_diagnostics(proc.stdout,proc.stderr,proc.returncode,self.marker)
        put(self.result/'seed-diagnostics.json',receipt)
        require(proc.returncode==0,'seed-once exit nonzero')
        require(receipt['controlled_success'] and metadata is not None,'seed diagnostics missing, invalid or incomplete')
        put(self.result/'seed.json',metadata);return metadata

    def sql(self, query, gate):
        require(self.db_cid is not None and not self.isolation_violation, 'DB identity not verified')
        require(self.service_cid('db','sql-db-identity')==self.db_cid,'DB container identity changed; refuse SQL')
        return self.cc(['exec','-T','db','psql','-X','-q','-A','-t','-v','ON_ERROR_STOP=1','-U','redmine','-d','redmine','-c','BEGIN READ ONLY; '+query+'; COMMIT;'],gate).stdout.strip()

    def snapshot(self, phase):
        # Independent DB session; no reliance on Redmine API for persisted state.
        query="SELECT COALESCE(json_agg(row_to_json(q) ORDER BY q.id),'[]'::json) FROM (SELECT i.id,i.project_id,i.author_id,i.tracker_id,i.status_id,s.is_closed,i.subject,i.description FROM issues i JOIN issue_statuses s ON s.id=i.status_id) q"
        rows=json.loads(self.sql(query,'sql-'+phase));require(isinstance(rows,list),'bad database snapshot')
        put(self.result/('sql-'+phase+'.json'), rows);return rows

    def wait_health(self, client, gate, *, probe=False):
        # Bounded GET-only readiness retries before business. No retries on writes.
        attempts=[]
        for _ in range(60):
            require(self.deadline>time.monotonic(),'readiness deadline reached')
            try:
                r=client.request('GET','/healthz' if probe else '/login', health_host=client.authority.split(':')[0] if probe else None)
                attempts.append(r.status)
                if 200<=r.status<300:
                    put(self.result/(gate+'.json'),attempts);return
            except (TransportConnectError,TransportReadError) as e:
                attempts.append(type(e).__name__)
            time.sleep(min(3,max(0,self.deadline-time.monotonic())))
        put(self.result/(gate+'.json'),attempts);raise ValueError(gate+' readiness failed')

    def cleanup_references(self, owner_names):
        own_ids=set(owner_names['containers'].values());proof={'network':None,'volumes':{}}
        for name,nid in owner_names['networks'].items():
            raw=json.loads(self.dc(['network','inspect',nid],'cleanup-network-identity').stdout)
            require(len(raw)==1 and raw[0]['Id']==nid and raw[0]['Name']==name and raw[0]['Labels']['com.docker.compose.project']==self.marker and raw[0]['Internal'] is True and raw[0]['Driver']=='bridge' and raw[0]['Options'].get('com.docker.network.bridge.gateway_mode_ipv4')=='isolated','cleanup network identity changed')
            members=set((raw[0].get('Containers') or {}));require(members<=own_ids,'cleanup network has foreign attachment')
            proof['network']={'id':nid,'name':name,'members':sorted(members)}
        for name in owner_names['volumes']:
            raw=json.loads(self.dc(['volume','inspect',name],'cleanup-volume-identity').stdout)
            require(len(raw)==1 and raw[0]['Name']==name and raw[0]['Driver']=='local' and not raw[0].get('Options') and raw[0]['Labels']['com.docker.compose.project']==self.marker,'cleanup volume identity/driver/options changed')
            refs=set(self.dc(['ps','-a','-q','--no-trunc','--filter','volume='+name],'cleanup-volume-references').stdout.split())
            require(refs<=own_ids,'cleanup volume has foreign reference')
            proof['volumes'][name]={'driver':'local','options_empty':True,'references':sorted(refs)}
        return proof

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
            else: result['resources_removed']=True
        finally:
            put(self.result/'cleanup.json',result)
            # Remove only this generated private directory. Do not remove shared images.
            if result['resources_removed']:
                shutil.rmtree(self.runtime)
        return result['resources_removed']

    def login(self, client, meta):
        page,doc=client.page('/login')
        form=doc.pick(lambda f: f.has('username') and f.has('password'))
        response=client.submit(page,form,{'username':meta['writer_login'],'password':self.creds['writer_password']},'/login')
        require(response.status in (302,303) and bool(list(client.cookies)), 'login did not establish an authenticated session')
        final=client.follow(response); require(final.status==200 and Document(final.body).logged_in(meta['writer_login']),'login final page lacks authenticated identity')
        _,account=client.page('/my/account'); require(account.logged_in(meta['writer_login']),'account page not authenticated')
        return account

    def check_issue(self,client,meta,row):
        path='/issues/'+str(row['id'])
        result,doc=client.page(path);require(url.urlsplit(result.target).path==path,'query redirected away from expected issue')
        require(doc.logged_in(meta['writer_login']) and row['subject'] in ' '.join(doc.text) and row['description'] in ' '.join(doc.text),'issue page identity/fields differ')
        page,form_doc=client.page(path+'/edit')
        require(form_doc.logged_in(meta['writer_login']),'edit page unauthenticated')
        form=form_doc.pick(lambda f:f.attrs.get('id')=='issue-form')
        checks=persisted_form_field_checks(form,row)
        self.issue_form_checks.append({'mode':client.mode,'issue_id':row['id'],'fields':checks})
        put(self.result/'issue-form-field-checks.json',self.issue_form_checks)
        require(all(x['count']==1 and x['exact_match'] for x in checks.values()), 'issue form persisted fields mismatch')
        return page,form

    def expect_rows(self,phase,expected):
        actual=self.snapshot(phase)
        require(actual==sorted(expected,key=lambda r:r['id']),phase+' persisted rows/count differ')
        return actual

    def read_only_business(self,client,meta,seed,label):
        self.phase=label
        account=self.login(client,meta)
        self.check_issue(client,meta,seed)
        api=client.request('GET','/issues/'+str(seed['id'])+'.json',api_credentials=(meta['writer_login'],self.creds['writer_password']))
        require(api.status==200 and api.headers.get_content_type()=='application/json','known issue API read failed')
        obj=json.loads(api.body)['issue'];require(obj['id']==seed['id'] and obj['subject']==seed['subject'] and obj['description']==seed['description'] and obj['project']['id']==seed['project_id'] and obj['author']['id']==seed['author_id'] and obj['status']['id']==seed['status_id'],'known issue API fields mismatch')
        targets=[client.target(x,'/my/account') for x in account.stylesheets if x.startswith('/assets/') or x.startswith(client.origin+'/assets/')]
        require(bool(targets),'actual authenticated page has no same-origin asset')
        target=targets[0] if self.static_reference is None else self.static_reference['target']
        require(target in targets,'equivalent authenticated asset absent')
        asset=client.request('GET',target,static=True)
        require(asset.status==200 and asset.headers.get_content_type()=='text/css' and bool(asset.body),'stylesheet response invalid')
        receipt={'target':target,'body_bytes':len(asset.body),'body_sha256':hashlib.sha256(asset.body).hexdigest()}
        if self.static_reference is None:self.static_reference=receipt
        else:require(receipt==self.static_reference,'direct/proxy/restart stylesheet mismatch')
        put(self.result/('asset-'+label+'.json'),dict(receipt,target=url.urlsplit(receipt['target']).path))
        self.expect_rows(label,[seed])
        events=[e for e in self.events if e['phase']==label]
        require(len(events)==8 and sum(e['method']=='POST' and e['path']=='/login' and e['status'] in (302,303) for e in events)==1 and sum(e['method']=='GET' and e['status']==200 for e in events)==7,'read-only business event set mismatch')
        put(self.result/('read-'+label+'.json'),{'mode':client.mode,'events':8,'login':True,'known_issue_page_edit_API':True,'asset_exact_match':True,'sql_exact_seed_only':True,'issue_business_mutations':0})

    def read_log_streams(self,label):
        require(self.deadline-time.monotonic()>3,'insufficient log-read budget')
        time.sleep(0.5) # fixed bounded settlement, not a retry
        for name in ('app','gateway'):
            cid=self.running_ids[name]
            require(self.dc(['inspect','--format','{{.Id}}',cid],'log-'+label+'-exact-'+name).stdout.strip()==cid,'log container identity changed')
            require(self.dc(['inspect','--format','{{.HostConfig.LogConfig.Type}}',cid],'log-'+label+'-driver-'+name).stdout.strip()=='json-file','log driver changed')
        # Exact fully owned CIDs, including stopped app; never read another
        # container's logs or archive any raw credentials-bearing lines.
        a=self.dc(['logs',self.running_ids['app']],'app-log-read-'+label)
        g=self.dc(['logs',self.running_ids['gateway']],'gateway-log-read-'+label)
        return a.stdout+'\n'+a.stderr,g.stdout+'\n'+g.stderr

    def correlate_read_segment(self,label,phases):
        validate_new_log_ids(self.events)
        expected=[e for e in self.events if e['phase'] in phases]
        require(len(expected)==16,'read segment requires exactly two full entry sets')
        app,gateway=self.read_log_streams(label)
        receipts=correlate_new_reads(expected,app,gateway,self.creds['authority'])
        require(len(receipts)==len(expected),'read log receipt coverage mismatch')
        put(self.result/('correlation-'+label+'.json'),receipts)

    def stop_owned_app(self):
        own_app=self.service_cid('app','stop-app-before-identity')
        require(self.dc(['inspect','--format','{{json .State.Running}}',own_app],'stop-app-before-running').stdout.strip()=='true','app not running before stop')
        self.dc(['stop',own_app],'stop-owned-app',timeout=60)
        stopped_id=self.dc(['inspect','--format','{{.Id}}',own_app],'stop-app-after-id').stdout.strip()
        stopped_running=json.loads(self.dc(['inspect','--format','{{json .State.Running}}',own_app],'stop-app-after-running').stdout)
        stopped_status=self.dc(['inspect','--format','{{.State.Status}}',own_app],'stop-app-after-status').stdout.strip()
        require(stopped_id==own_app and stopped_running is False and stopped_status=='exited','exact owned app not confirmed stopped')
        put(self.result/'owned-app-stopped-state.json',{'cid':own_app,'before_running':True,'after_running':False,'after_status':stopped_status})

    def verify_stopped_network(self):
        require(self.ownership()==self.initial_owned_names,'owned resources changed during stop')
        own_refs=self.cleanup_references(self.initial_owned_names)
        stopped_cid=self.running_ids['app'];old_ip=self.endpoints['direct']['ip']
        expected={self.running_ids[name]:self.initial_running[name]['isolated_runtime']['ip'] for name in ('db','gateway','client')}
        for name in ('db','gateway','client'):
            cid=self.service_cid(name,'stop-remaining-'+name)
            require(cid==self.running_ids[name] and self.dc(['inspect','--format','{{json .State.Running}}',cid],'stop-remaining-running-'+name).stdout.strip()=='true','remaining owned service not running')
        raw=self.dc(['network','inspect',self.network_id],'stopped-network-exact').stdout
        try:proof=exact_network_peers(raw,self.marker,self.network_id,expected,old_ip)
        except Exception:self.isolation_violation=True;raise
        require(proof['subnet']==self.subnet and stopped_cid not in proof['exact_members'],'stopped app endpoint still attached')
        put(self.result/'stopped-network.json',{'network':proof,'owned_refs':own_refs,'stopped_app_cid':stopped_cid,'stopped_ip':old_ip})

    def stopped_health_once(self):
        require(self.deadline-time.monotonic()>20,'insufficient stopped-health deadline')
        require(self.service_cid('client','stopped-probe-worker')==self.client_cid,'stopped probe worker CID changed')
        request={'kind':'stopped_health','connect_timeout_s':5,'mode':'direct','authority':self.creds['authority'],'endpoints':self.endpoints,'subnet':self.subnet,'method':'GET','target':'/healthz','headers':{'Host':self.creds['authority'].split(':')[0],'Connection':'close','Accept-Encoding':'identity'},'body_b64':None,'timeout_s':15,'not_after_unix_ns':time.time_ns()+15_000_000_000}
        raw=self.dc(['exec','-i','--user','65532:65532',self.client_cid,'python3','-B','/opt/a31/transport_worker.py'],'stopped-health-worker-once',timeout=19,private_input=json.dumps(request)).stdout
        try:
            require(len(raw)<=8192,'stopped-probe response too large')
            receipt=stopped_probe_projection(strict_json(raw))
        except Exception:
            put(self.result/'stopped-probe.json',{'controlled_receipt_valid':False,'transport_unreachable':False})
            raise GateError('invalid stopped-probe response') from None
        passed=stopped_probe_pass(receipt)
        put(self.result/'stopped-probe.json',dict(receipt,controlled_receipt_valid=True,transport_unreachable=passed,mode='direct',method='GET',path='/healthz',expected_peer=self.endpoints['direct']))
        require(passed,'stopped app not proven unreachable by actual connect error')

    def require_still_stopped(self,label):
        cid=self.running_ids['app']
        require(self.dc(['inspect','--format','{{.Id}}',cid],label+'-exact-app').stdout.strip()==cid,'stopped app CID changed')
        require(self.dc(['inspect','--format','{{json .State.Running}}',cid],label+'-app-running').stdout.strip()=='false' and self.dc(['inspect','--format','{{.State.Status}}',cid],label+'-app-status').stdout.strip()=='exited','app no longer actually stopped')

    def stopped_proxy_once(self):
        require(self.deadline-time.monotonic()>20,'insufficient stopped proxy budget')
        time.sleep(3) # cover default 2s active interval + 500ms timeout, NOT a timing proof
        self.require_still_stopped('pre-stopped-proxy')
        self.phase='stopped-proxy-fault'
        proxy=self.client('proxy')
        response=proxy.request('GET','/login')
        event=self.events[-1]
        require(event['phase']=='stopped-proxy-fault' and event['request_id']==response.request_id,'wrong stopped proxy event')
        validate_new_log_ids(self.events)
        put(self.result/'stopped-proxy-http.json',{'request_id':response.request_id,'status':response.status,'body_bytes':len(response.body),'body_sha256':hashlib.sha256(response.body).hexdigest(),'content_type_plain':response.headers.get_content_type()=='text/plain'})
        app,gateway=self.read_log_streams('stopped-proxy')
        receipt=correlate_stopped_gateway(event,response.body,response.headers.get_content_type(),app,gateway,self.creds['authority'])
        put(self.result/'correlation-stopped-proxy.json',receipt)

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
        self.read_only_business(self.client('direct'),meta,seed,'direct-read-before-stop')
        self.read_only_business(self.client('proxy'),meta,seed,'proxy-read-before-stop')
        self.phase='before-stop-log-correlation'
        self.correlate_read_segment('before-stop',('direct-read-before-stop','proxy-read-before-stop'))
        self.phase='own-app-stop-precheck';self.stop_owned_app();self.verify_stopped_network()
        self.stopped_health_once()
        self.stopped_proxy_once()
        self.phase='restart-identity'
        self.require_still_stopped('pre-restart')
        self.dc(['start',self.running_ids['app']],'restart-owned-app',timeout=90)
        self.recheck_app_after_restart();self.verify_worker_topology('after-restart')
        self.phase='restart-readiness';probe=self.client('direct')
        self.wait_health(probe,'app-restart-health-alias',probe=True)
        require(200<=probe.request('GET','/up').status<300,'restarted native /up did not pass')
        require(self.service_cid('app','restart-redmine-version-identity')==self.running_ids['app'],'Redmine version container changed')
        redmine=self.dc(['exec','--user','redmine',self.running_ids['app'],'bundle','exec','rails','runner','-e','production',"puts 'A31_RECOVERY_VERSION '+Redmine::VERSION.to_s"],'restart-redmine-version',timeout=90).stdout
        require([line for line in redmine.splitlines() if line.startswith('A31_RECOVERY_VERSION ')]==['A31_RECOVERY_VERSION 6.1.7.stable'],'restart Redmine version changed')
        put(self.result/'restart-redmine-version.json',{'version':'6.1.7.stable','same_app_cid':True})
        self.phase='proxy-restart-readiness';self.wait_health(self.client('proxy'),'proxy-restart-login-ready')
        self.read_only_business(self.client('direct'),meta,seed,'direct-read-after-restart')
        self.read_only_business(self.client('proxy'),meta,seed,'proxy-read-after-restart')
        self.phase='after-restart-log-correlation'
        self.correlate_read_segment('after-restart',('direct-read-after-restart','proxy-read-after-restart'))
        self.expect_rows('after-restart-final',[seed])
        require(not any(e['method']=='POST' and e['path']!='/login' for e in self.events),'supplement wrote an issue')
        put(self.result/'recovery-supplement-gates.json',{'fresh_seed_only':True,'new_before_stop_direct_proxy_read':True,'new_before_stop_log_correlation':True,'actual_owned_app_stop':True,'actual_stopped_connect_failure':True,'actual_stopped_proxy_HTTP_fault_correlation':True,'actual_same_CID_restart':True,'new_after_restart_direct_proxy_read':True,'new_after_restart_log_correlation':True,'sql_final_seed_exact':True,'issue_business_mutations':0,'old_V9_CRUD_log_correlation':False,'browser':False,'host_loopback':False,'dual_instance':False,'A3_1_full_pass':False})


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    mode=parser.add_mutually_exclusive_group(required=True);mode.add_argument('--render-only',action='store_true');mode.add_argument('--execute',action='store_true')
    parser.add_argument('--authorized-window',action='store_true')
    parser.add_argument('--result',type=Path,required=True)
    parser.add_argument('--docker',required=True,help='absolute path to actual Docker CLI')
    parser.add_argument('--compose-plugin',help='optional absolute authenticated Compose plugin path for private DOCKER_CONFIG')
    parser.add_argument('--docker-host',required=True,help='explicit local Unix socket; render-only may point at absent socket')
    parser.add_argument('--budget-seconds',type=int,default=2700)
    a=parser.parse_args()
    require(Path(a.docker).is_absolute() and Path(a.docker).is_file(),'docker CLI must be an absolute existing file')
    require(re.fullmatch(r'unix:///[^\r\n]+',a.docker_host) is not None,'only explicit local Unix Docker endpoint allowed')
    require(300<=a.budget_seconds<=3600,'budget must be 5–60 min, reserves 3 min cleanup')
    if a.execute:
        require(a.authorized_window,'execution needs explicit approved exclusive window')
        require(stat.S_ISSOCK(Path(a.docker_host[7:]).stat().st_mode),'Docker endpoint not a real local Unix socket')
    # Keep all secret files inside unique 0700 directory; only sanitized evidence in result.
    os.umask(0o077)
    manifest=verify_stage();run=Run(a,manifest);ok=False;cleanup_ok=False;reason=None
    def interrupted(signum,frame):
        if run.cleaning: return
        raise InterruptedError('operator interrupt')
    signal.signal(signal.SIGTERM,interrupted);signal.signal(signal.SIGINT,interrupted)
    signal.signal(signal.SIGALRM,lambda *_: (_ for _ in ()).throw(DeadlineExceeded('absolute execution deadline')))
    signal.setitimer(signal.ITIMER_REAL,max(0.001,run.deadline-time.monotonic()))
    try:
        if a.render_only:
            run.configuration();ok=True
        else:
            run.actual();ok=True
    except Exception as e:
        # Only known local gate text is safe; never dump transport/app/DB exception data or raw stderr.
        reason=type(e).__name__
        if isinstance(e,GateError):
            reason += ': '+e.args[0]
        if a.execute and run.db_identity_verified and run.deadline-time.monotonic()>10:
            try: run.snapshot('unknown-or-failed-final')
            except Exception: pass
    finally:
        try: cleanup_ok=run.cleanup()
        except Exception: cleanup_ok=False
        finally: signal.setitimer(signal.ITIMER_REAL,0)
        put(run.result/'outcome.json',{'mode':'render-only' if a.render_only else 'execute','passed':ok and cleanup_ok,'actual_recovery_new_read_log_supplement_pass':bool(a.execute and ok and cleanup_ok),'actual_automated_single_instance_form_api_asset_pass':False,'actual_in_network_http_pass':False,'actual_host_loopback_gateway_pass':False,'actual_single_instance_business_pass':False,'actual_browser_or_official_client_pass':False,'A3_1_full_pass':False,'cleanup_pass':cleanup_ok,'build_termination_unconfirmed':run.build_uncertain,'handoff_requires_manual_daemon_check':bool(run.build_uncertain or not cleanup_ok),'error':reason,'phase':run.phase,'elapsed_s':time.monotonic()-run.started,'note':'render-only is configuration validation, no business evidence' if a.render_only else 'Recovery-only isolated-network new read/log supplement; V9 historical CRUD correlation, browser/host loopback and dual replica remain pending'})
        print('Outcome:', 'PASS' if ok and cleanup_ok else 'BLOCKED', 'render-only' if a.render_only else 'actual', 'result',run.result)
    return 0 if ok and cleanup_ok else 1


if __name__=='__main__':
    sys.exit(main())
