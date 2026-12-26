"""Outer independent receipt/SQL/log checks for the real A3.2 browser worker."""
import hashlib,json,re,time
from pathlib import Path
from collections import Counter
from urllib.parse import urlencode
from a32_live import strict_json,canonical,require,sha,correlate_epoch,RID_RE,verify_browser_session,verify_viewer_browser_visibility,MODES
from a32_fixture import fixture_spec
TRUE_KEYS={'project_owns_all','project_network_internal','network_ipv4_isolated','only_project_network','no_published_ports','no_daemon_socket','readonly_root','private_shm','cap_drop_all','no_new_privileges','no_external_route'}
def bind_dict(b):
    return {k:(dict(getattr(b,k)) if k in ('projects','issues') else getattr(b,k)) for k in ('marker','writer_id','viewer_id','manager_role_id','viewer_role_id','tracker_id','open_status_id','closed_status_id','projects','issues','missing_issue_id')}
def expected_dynamic(b,mode,actor):
    x=[('GET','/my/account','absent',302),('GET','/login','exact_back_url',200),('GET','/login','absent',200),('POST','/login','absent',302),('GET','/my/page','absent',200),('GET','/my/account','absent',200),('GET','/my/account','absent',200)]
    if actor=='viewer':x.extend([('GET',f"/issues/{b.issues[mode+'-open-a']}",'absent',200),('GET',f"/issues/{b.issues[mode+'-hidden']}",'absent',403)])
    return x+[('GET','/logout','absent',200),('POST','/logout','absent',302),('GET','/','absent',302),('GET','/login','exact_home_back_url',200),('GET','/my/account','absent',302),('GET','/login','exact_back_url',200)]
def static(path):return path=='/favicon.ico' or path.startswith(('/assets/','/themes/','/plugin_assets/','/images/','/javascripts/','/stylesheets/'))
def validate(b,mode,actor,v,proof,proof_sha,before,after,seen):
    require(set(v)=={'mode','actor','browser_version','session','visibility','form_proofs','http_receipts','network_audit','browser_closed','external_log_sql_pending','proof_sha256'} and v['mode']==mode and v['actor']==actor and v['browser_version']=='151.0.7922.34' and v['browser_closed'] is True and v['external_log_sql_pending'] is True and v['proof_sha256']==proof_sha,'browser_worker_schema')
    s=verify_browser_session(b,mode,actor,v['session'],before,after)
    if actor=='viewer': vis=verify_viewer_browser_visibility(b,mode,v['visibility'],before,after)
    else:require(v['visibility']==[],'writer_visibility_unplanned');vis=None
    require(set(v['form_proofs'])=={'/login','/logout'},'browser_forms')
    for f in v['form_proofs'].values():
        require(set(f)=={'csrf_matches_dom','origin_header','referer_header','host_header'} and f['csrf_matches_dom'] is True and all(f[x] in ('exact','not_observed') for x in ('origin_header','referer_header','host_header')),'browser_form_proof')
    rows=v['http_receipts'];require(type(rows) is list and 13<=len(rows)<=512,'browser_http_count')
    out=[];rids=set();kinds=[]
    for row in rows:
        require(set(row)=={'method','path','status','rid','peer_verified','peer_ipv4','peer_port','location_same_origin','query_kind','static'},'browser_http_schema')
        path=row['path'];kind=row['query_kind'];rid=row['rid'];is_static=static(path)
        require(re.fullmatch(r'/[A-Za-z0-9._~/-]{0,239}',path) is not None and not any(x in ('.','..') for x in path.split('/')) and row['static'] is is_static and type(row['status']) is int and row['status'] in (200,204,302,303,304,403),'browser_http_value')
        require(row['peer_verified'] is True and row['peer_ipv4']==proof['expected_ipv4'] and row['peer_port']==proof['expected_port'],'browser_peer')
        require(row['location_same_origin'] is (True if row['status'] in (302,303) else None),'browser_redirect_status')
        require((rid is None and is_static and mode=='direct') or (type(rid) is str and RID_RE.fullmatch(rid) and rid not in seen and rid not in rids),'browser_global_rid')
        if rid is not None:rids.add(rid)
        if is_static:require(row['method'] in ('GET','HEAD') and kind in ('absent','static_version') and row['status'] in (200,204,304),'browser_static')
        else:kinds.append((row['method'],path,kind,row['status']))
        target=path
        if kind in ('exact_back_url','exact_home_back_url'):
            require(path=='/login','browser_back_url_path');target+='?'+urlencode({'back_url':proof['origin']+('/my/account' if kind=='exact_back_url' else '/')})
        elif kind=='static_version':require(is_static,'browser_static_query')
        else:require(kind=='absent','browser_query_kind')
        out.append({'rid':rid,'method':row['method'],'target':target,'status':row['status'],'mode':mode,'static':is_static,'static_query_unarchived':kind=='static_version'})
    require(kinds==expected_dynamic(b,mode,actor),'browser_dynamic_coverage_order')
    # Primary paths/statuses/RIDs must identify the actual observed rows, not a separately produced assertion.
    selected={x['rid']:x for x in rows if x['rid'] is not None}
    primary=v['session']+v['visibility'];pids=[x['rid'] for x in primary]
    require(len(pids)==len(set(pids)) and all((selected.get(x['rid'],{}).get('method'),selected.get(x['rid'],{}).get('path'),selected.get(x['rid'],{}).get('status'),selected.get(x['rid'],{}).get('query_kind'))==(x['method'],x['path'],x['status'],'absent') for x in primary),'browser_primary_rid_binding')
    order={r['rid']:i for i,r in enumerate(rows) if r['rid'] is not None}
    require([order[x['rid']] for x in v['session']]==sorted(order[x['rid']] for x in v['session']),'browser_primary_chronology')
    if actor=='viewer':require(order[v['session'][4]['rid']]<order[v['visibility'][0]['rid']]<order[v['visibility'][1]['rid']]<order[v['session'][5]['rid']],'viewer_inside_session')
    audit=v['network_audit'];require(set(audit)=={'hops','pending','failed','redirects'} and audit['pending']==audit['failed']==0 and type(audit['redirects']) is int,'browser_audit_schema')
    hops=audit['hops'];require(type(hops) is list and len(hops)==len(rows),'browser_hop_count')
    chains={}
    for i,h in enumerate(hops,1):
        require(set(h)=={'sequence','network_id_digest','method','path','query_kind','response_seen','peer_verified','status','terminal'} and h['sequence']==i and re.fullmatch(r'[a-f0-9]{64}',h['network_id_digest']) and h['response_seen'] is True and h['peer_verified'] is True and h['terminal'] in ('finished','redirect'),'browser_hop_schema')
        require((h['terminal']=='redirect')==(h['status'] in (302,303)),'browser_hop_terminal')
        chains.setdefault(h['network_id_digest'],[]).append(h)
    require(audit['redirects']==sum(h['terminal']=='redirect' for h in hops) and Counter((h['method'],h['path'],h['query_kind'],h['status']) for h in hops)==Counter((h['method'],h['path'],h['query_kind'],h['status']) for h in rows),'browser_hop_bijection')
    for c in chains.values():require([h['terminal'] for h in c]==['redirect']*(len(c)-1)+['finished'],'browser_terminal_chain')
    redirects=[[(x['method'],x['path'],x['query_kind'],x['status']) for x in c] for c in chains.values() if len(c)>1]
    require(redirects==[
        [('GET','/my/account','absent',302),('GET','/login','exact_back_url',200)],
        [('POST','/login','absent',302),('GET','/my/page','absent',200)],
        [('POST','/logout','absent',302),('GET','/','absent',302),('GET','/login','exact_home_back_url',200)],
        [('GET','/my/account','absent',302),('GET','/login','exact_back_url',200)]],'browser_auth_redirect_chains')
    return out,rids,{'session':s,'visibility':vis,'http_receipts':rows,'network_audit':audit,'form_proofs':v['form_proofs'],'browser_closed':True,'raw_browser_data_retained':False}

def execute(business,seed):
    r=business.r;b=business.b
    for mode in MODES:
        for actor in ('writer','viewer'):
            label=mode+'-'+actor;r.phase='a32-browser-'+label
            require(r.deadline-time.monotonic()>345,'browser_budget')
            before=business.snapshot(label+'-browser-before')
            require(before==seed,'browser_seed_changed')
            cid,actual=r.browser_current();worker=r.browser_identity(cid,actual)
            ep=r.endpoints[mode]
            p={'schema':'a32-browser-v1','marker':b.marker,'mode':mode,'actor':actor,'origin':'http://'+r.creds['authority'],
               'source_commit':'2c695443a9acc9a338aa02ebf42b1cd8b8c5b55c','source_tree':'be4a67804c30012baf2462c3efdeb7f232973cc1',
               'image_manifest':'sha256:51d31fdfacb0cff99a1a724152e34ae408d2bd4e7da310ff157450f49261cc59','image_config':'sha256:17c62ea0e231dc5999c470e5e0352549803953d2044b4b17c4cd2f56b4c1df88',
               'expected_ipv4':ep['ip'],'expected_port':ep['port'],'expected_subnet':r.subnet,'worker_ipv4':worker['ip'],'worker_iface':worker['iface'],'worker_uid':worker['uid'],'worker_gid':worker['gid'],'gateway_binary_sha256':r.initial_gateway_binary,
               'bindings':bind_dict(b),'issue_paths':[f"/issues/{b.issues[mode+'-open-a']}",f"/issues/{b.issues[mode+'-hidden']}"],**{k:worker[k] for k in TRUE_KEYS}}
            require(all(p[k] is True for k in TRUE_KEYS),'browser_actual_isolation')
            raw=canonical(p);proof_sha=sha(raw);dst=r.inputs/'a32-runtime-proof.json';tmp=r.inputs/'a32-runtime-proof.new'
            with tmp.open('xb') as f:f.write(raw)
            tmp.chmod(0o444);tmp.replace(dst)
            business.private_write(r.result,'browser-proof-'+label+'.json',{'sha256':proof_sha,'mode':mode,'actor':actor,'actual_peer':ep,'actual_worker_isolation':True})
            logs=r.phase_logs('a32-browser-'+label+'-before')
            secret={'username':r.marker+'-'+actor,'password':r.creds[actor+'_password']}
            proc=r.dc(['exec','-i','--user','pwuser',cid,'timeout','--signal=TERM','--kill-after=5s','285s','/bin/sh','/inputs/a32-browser-entry.sh',label,proof_sha,'240'],'a32-browser-'+label,timeout=300,ok=False,private_input=json.dumps(secret))
            del secret
            if proc.returncode!=0:
                business.private_write(r.result,'browser-failure-'+label+'.json',{'rc':proc.returncode,'raw_output_retained':False})
                require(False,'actual_browser_worker_failure')
            summary=strict_json(proc.stdout)
            require(set(summary)=={'rc','result_sha256','bytes','phase'} and summary['rc']==0 and summary['phase']=='actual_browser_candidate_external_gates_pending' and type(summary['bytes']) is int and 0<summary['bytes']<=524288 and re.fullmatch(r'[a-f0-9]{64}',summary['result_sha256']),'browser_worker_summary')
            r.browser_current()
            res=r.dc(['exec','--user','pwuser',cid,'cat','/tmp/a32-results-'+label+'/session.json'],'a32-browser-result-'+label,timeout=10).stdout.encode()
            require(len(res)==summary['bytes'] and sha(res)==summary['result_sha256'],'browser_worker_hash')
            after=business.snapshot(label+'-browser-after');require(after==seed,'browser_business_changed')
            events,ids,safe=validate(b,mode,actor,strict_json(res),p,proof_sha,before[0],after[0],business.ids)
            business.private_write(r.result,'browser-session-'+label+'.json',safe)
            log_end=r.phase_logs('a32-browser-'+label+'-after')
            business.private_write(r.result,'browser-logs-'+label+'.json',business.correlate_logs('browser-'+label,events,logs,log_end))
            business.ids.update(ids);business.browser_safe.append({'mode':mode,'actor':actor,'primary':8,'visibility':2 if actor=='viewer' else 0,'http_count':len(events),'log_and_sql_pass':True})
    require(len(business.browser_safe)==4,'browser_four_sessions')
    business.private_write(r.result,'browser-gates.json',{'all_four_actual_browser_session_permission_sql_log_pass':True,'sessions':business.browser_safe,'full_a3_2_pending_external_launcher':True})
