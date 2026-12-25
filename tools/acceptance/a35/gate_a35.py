#!/usr/bin/env python3
"""Pure trial completeness and comparative-stability reducer, NOT host admission."""
import argparse,collections,decimal,json,math,re,statistics
from pathlib import Path
from plan_a35 import make_plan, D, PG, NS, NB, require
Q=decimal.Decimal
# All participant reads occur outside measured traffic. Bounds apply to each
# individual capture and the entire chronological multi-process boundary.
MAX_CAPTURE_NS=100_000_000
MAX_EDGE_NS=250_000_000
MAX_CAPTURE_CLOCK_ERROR_NS=5_000_000
BASE_COUNTS={'200','502','503','504','transport','invalid_body'}

def number(x):
    require(type(x) in (float,int) and math.isfinite(x) and x>=0,'invalid numeric sample')
    return Q(str(x))

def integer(x): return type(x) is int and x>=0

def phase(counts,audit,frame,reqs):
    require(isinstance(counts,dict) and BASE_COUNTS<=set(counts) and all(integer(v) for v in counts.values()),'malformed counts')
    good=counts['200'];require(good>0 and all(k=='200' or v==0 for k,v in counts.items()),'non-200/error/empty samples')
    require(isinstance(audit,dict) and all(integer(v) for v in audit.values()) and audit=={'latency_count':good,'ttfb_count':good,'missing_ttfb':0},'sample audit mismatch')
    require(integer(reqs) and reqs==good,'fixture request count differs from complete responses')
    require(isinstance(frame,dict) and set(frame)<= {'content-length','chunked','close-delimited'} and all(integer(v) for v in frame.values()) and sum(frame.values())==good,'wire framing evidence incomplete')
    return good

def check_participant(a,b,start,end):
    require(isinstance(a,dict) and isinstance(b,dict),'participant schema')
    for key in ('pid','parent_pid','start_ticks','nice','cgroup_sha256'):
        require(a[key]==b[key],'participant identity changed')
    require(integer(a['pid']) and a['pid']>0 and integer(a['parent_pid']) and integer(a['start_ticks']) and a['start_ticks']>0 and type(a['nice']) is int and isinstance(a['cgroup_sha256'],str) and re.fullmatch(r'[0-9a-f]{64}',a['cgroup_sha256']) is not None,'participant identity malformed')
    for key in ('user_ticks','system_ticks'):
        require(integer(a[key]) and integer(b[key]) and b[key]>=a[key],'participant CPU counter drift')
    for q in (a,b):
        require(all(integer(q[k]) and q[k]>0 for k in ('rss_kib','peak_rss_kib','fd_count')) and (q['pss_kib'] is None or integer(q['pss_kib'])),'invalid participant resource')
        x,y,z=q['read_start_unix_ns'],q['read_end_unix_ns'],q['read_elapsed_ns']
        require(all(integer(v) for v in (x,y,z)) and x<y and 0<z<=MAX_CAPTURE_NS and y-x<=MAX_CAPTURE_NS and abs(y-x-z)<=MAX_CAPTURE_CLOCK_ERROR_NS,'participant capture duration or UTC disagreement')
    require(a['read_end_unix_ns']<=start<=end<=b['read_start_unix_ns'],'participant capture overlaps measurement')
    before=start-a['read_start_unix_ns'];after=b['read_end_unix_ns']-end
    require(before<=MAX_EDGE_NS and after<=MAX_EDGE_NS,'participant enclosing boundary exceeds 250ms')
    return before,after

def check_trial(expected,row):
    for key in ('server','behavior','bytes','clients','workers'):
        require(type(row[key]) is type(expected[key]) and row[key]==expected[key],f'trial field mismatch: {key}')
    require(type(row['trial']) is int and row['trial']==expected['sequence'],'missing/reordered trial')
    require(row['log_level']=='critical' and row['go_runtime']=={'num_cpu':4,'gomaxprocs':4,'explicit_gomaxprocs':False} and row['go_runtime']['explicit_gomaxprocs'] is False,'driver runtime policy')
    warm=phase(row['warmup_counts'],row['warmup_sample_audit'],row['warmup_wire_framing'],row['warmup_upstream_requests'])
    measured=phase(row['counts'],row['sample_audit'],row['wire_framing'],row['upstream_requests'])
    require(integer(row['all_upstream_requests']) and row['all_upstream_requests']==warm+measured and integer(row['unexpected_fixture_requests']) and row['unexpected_fixture_requests']==0,'fixture discrepancy')
    for n,total in (('new_connections',measured),('warmup_new_connections',warm),('downstream_new_connections',measured),('warmup_downstream_new_connections',warm)):
        require(integer(row[n]) and row[n]<=total,'malformed connection counters')
    # First business use may occur on an already-open TCP connection; do not
    # equate business opens to same-window accepts. Startup health is included
    # in warmup accepts and all totals may include post-measure health probes.
    for k in ('warmup_fixture_tcp_accepts','fixture_tcp_accepts','all_fixture_tcp_accepts','all_upstream_connections','upstream_health_requests'):
        require(integer(row[k]),'fixture cumulative counter missing')
    require(row['all_upstream_connections']==row['warmup_new_connections']+row['new_connections'] and row['warmup_fixture_tcp_accepts']>=row['warmup_new_connections'] and row['all_fixture_tcp_accepts']>=max(row['all_upstream_connections'],row['warmup_fixture_tcp_accepts']+row['fixture_tcp_accepts']),'fixture cumulative counter disagreement')
    secs=number(row['seconds']);require(secs>=15,'measurement shorter than frozen window')
    start,end=row['measure_start_unix_ns'],row['measure_end_unix_ns'];require(integer(start) and integer(end) and end>start and abs(Q(end-start)/Q(10**9)-secs)<Q('.05'),'measurement timestamp disagreement')
    require(integer(row['process_hz']) and row['process_hz']>0,'missing HZ')
    driver=row['driver_process'];db,da=driver['before'],driver['after']
    require(db['pid']==1 and db['parent_pid']==0,'driver is not inner PID1')
    edges=[check_participant(db,da,start,end)]
    rps=number(row['success_rps']);require(rps>0 and abs(rps-Q(measured)/secs)<=rps*Q('1e-12'),'RPS recomputation mismatch')
    for a,b in (('p50_us','p99_us'),('ttfb_p50_us','ttfb_p99_us')):require(number(row[a])<=number(row[b]),'bad percentile order')
    require(number(row['ttfb_p50_us'])<=number(row['p50_us']) and number(row['ttfb_p99_us'])<=number(row['p99_us']),'TTFB exceeds full latency')
    require(row['owned_backend_exited'] is True,'missing driver cleanup receipt')
    backend=row['backend_processes'];resource=row['backend_resources'];expected_n=0 if expected['server']==D else (1 if expected['server']==PG else 5)
    if expected_n==0: require(backend is None and resource is None and row['frame_metrics'] is None,'direct resource scope')
    else:
        require(isinstance(backend,list) and len(backend)==expected_n and isinstance(resource,dict),'backend process accounting')
        participants=[x['before'] for x in backend]
        require(len({x['pid'] for x in participants})==expected_n and all(x['pid']!=1 for x in participants),'duplicated backend PID')
        masters=[a for a in participants if a['parent_pid']==1]
        require(len(masters)==1 and all(a['parent_pid']==masters[0]['pid'] for a in participants if a is not masters[0]),'backend master/worker topology mismatch')
        ticks=0;rss=0;rss_before=0;hwm=0;fds=0;pssb=[];pssa=[]
        for x in backend:
            a,b=x['before'],x['after']
            edges.append(check_participant(a,b,start,end))
            require(a['cgroup_sha256']==db['cgroup_sha256'],'backend and common driver cgroup mismatch')
            ticks+=b['user_ticks']-a['user_ticks']+b['system_ticks']-a['system_ticks'];rss+=b['rss_kib'];rss_before+=a['rss_kib'];hwm+=b['peak_rss_kib'];fds+=b['fd_count'];pssb.append(a['pss_kib']);pssa.append(b['pss_kib'])
        require(ticks==resource['cpu_ticks'] and rss==resource['rss_sum_after_kib'] and rss_before==resource['rss_sum_before_kib'] and hwm==resource['vmhwm_sum_upper_bound_kib'] and fds==resource['fds_after'],'backend aggregate differs from contributors')
        require((None if None in pssb else sum(pssb))==resource['pss_sum_before_kib'] and (None if None in pssa else sum(pssa))==resource['pss_sum_after_kib'],'PSS aggregate mismatch')
        require(abs(number(resource['cpu_percent'])-Q(100*ticks)/Q(row['process_hz'])/secs)<=Q('1e-8'),'CPU aggregate differs')
        if expected['server']==PG:
            m=row['frame_metrics'];require(isinstance(m,dict) and m['pulsegate_proxy_body_frame_peak_bytes']>0 and all(m[x]==0 for x in ('pulsegate_proxy_body_frame_bytes','pulsegate_output_buffer_bytes','pulsegate_upstream_pool_waiters')),'PG frame/pool not drained')
        else: require(row['frame_metrics'] is None,'Nginx must not claim PG gauge')
    return {'success_rps':rps,'p50_us':number(row['p50_us']),'p99_us':number(row['p99_us']),'before_enclosing_ns':max(x[0] for x in edges),'after_enclosing_ns':max(x[1] for x in edges)}

def stats(rows):
    return {k:{'min':min(x[k] for x in rows),'median':statistics.median(x[k] for x in rows),'max':max(x[k] for x in rows)} for k in ('success_rps','p50_us','p99_us')}

def width(s):
    require(s['median']>0,'median zero; stability unavailable')
    return Q(100)*(s['max']-s['min'])/s['median']

def group_decision(rows):
    out=[]
    for g in range(1,7):
        one=[(e,r) for e,r in rows if e['group']==g]
        keyed=collections.defaultdict(list)
        for e,r in one:keyed[e['phase'] if e['server']==D else e['server']].append(r)
        require(all(len(x)==3 for x in keyed.values()),'group repeat count')
        summary={k:stats(v) for k,v in keyed.items()}
        before=summary['direct-before'];after=summary['direct-after']
        drift={k:Q(100)*(after[k]['median']-before[k]['median'])/before[k]['median'] for k in ('success_rps','p99_us')}
        wide={a:{k:width(s) for k,s in b.items()} for a,b in summary.items()}
        direct_stable=abs(drift['success_rps'])<10 and abs(drift['p99_us'])<20
        repeat_stable=all(v<20 for b in wide.values() for v in b.values())
        base_direct=statistics.median(x['success_rps'] for v in (keyed['direct-before'],keyed['direct-after']) for x in v)
        ratios={a:s['success_rps']['median']/base_direct for a,s in summary.items() if not a.startswith('direct-')}
        # Group 6 is paced at 512 KiB/s/client even for direct. Its ratio
        # describes completion rate under that pace, not physical capacity.
        capacity=None if g==6 else {a:v>=Q('.8') for a,v in ratios.items()}
        paced_ratios=ratios if g==6 else None
        reviews={}
        for candidate,reference in ((NS,PG),(NB,NS)):
            if candidate not in summary: continue
            c,r=summary[candidate],summary[reference]
            review=c['success_rps']['median']<=Q('.95')*r['success_rps']['median'] and c['success_rps']['median']<r['success_rps']['min'] or c['p99_us']['median']>=Q('1.10')*r['p99_us']['median'] and c['p99_us']['median']>r['p99_us']['max']
            reviews[candidate+'_vs_'+reference]={'a1_difference_review_trigger':bool(review),'authorizes_retest':False}
        out.append({'group':g,'direct_drift_percent':drift,'range_width_percent':wide,'statistics':summary,'direct_stable':direct_stable,'repeat_stable':repeat_stable,'proxy_near_direct_capacity':capacity,'slow_reader_paced_completion_ratio_vs_direct':paced_ratios,'participant_enclosing_max_before_ns':max(row['before_enclosing_ns'] for _,row in one),'participant_enclosing_max_after_ns':max(row['after_enclosing_ns'] for _,row in one),'participant_cpu_scope':'counter delta enclosing measurement, normalized by measured duration; raw boundaries retained','comparison_review':reviews})
    return out

def evaluate(raw):
    expected=make_plan();require(isinstance(raw,list) and len(raw)==len(expected),'requires all 78 actual trial results; no splicing')
    rows=[(e,check_trial(e,r)) for e,r in zip(expected,raw)]
    groups=group_decision(rows)
    # Stable synthetic evidence is NOT business equivalence, release permission,
    # host-isolation proof, resource ownership, retest authorisation, or A3.5 PASS.
    return {'scope':'synthetic result shape and comparative stability only','all_78_trial_records_valid':True,'stable':all(g['direct_stable'] and g['repeat_stable'] for g in groups),'groups':groups,'a35_overall_pass':None,'requires_external_host_business_and_cleanup_gates':True}

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('results',type=Path);a=p.parse_args()
    r=evaluate(json.loads(a.results.read_bytes()));print(json.dumps(r,default=str,sort_keys=True,indent=2));return 0 if r['stable'] else 2
if __name__=='__main__':raise SystemExit(main())
