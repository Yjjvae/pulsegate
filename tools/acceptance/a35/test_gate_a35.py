import copy,unittest
from plan_a35 import make_plan,D,PG
from gate_a35 import evaluate,Q

def pair(pid,parent,ticks,system_delta):
 a={'pid':pid,'parent_pid':parent,'start_ticks':ticks,'nice':0,'cgroup_sha256':'a'*64,'user_ticks':1,'system_ticks':1,'rss_kib':10,'peak_rss_kib':20,'fd_count':4,'pss_kib':None,'read_start_unix_ns':970000000,'read_end_unix_ns':975000000,'read_elapsed_ns':5000000}
 b={**a,'user_ticks':2,'system_ticks':1+system_delta,'read_start_unix_ns':16025000000,'read_end_unix_ns':16030000000}
 return {'before':a,'after':b}

def row(e):
 n=100;cnt={'200':n,'502':0,'503':0,'504':0,'transport':0,'invalid_body':0};audit={'latency_count':n,'ttfb_count':n,'missing_ttfb':0}
 r={**{k:e[k] for k in ('server','behavior','bytes','clients','workers')},'trial':e['sequence'],'seconds':15,'success_rps':n/15,'counts':cnt,'warmup_counts':cnt,'warmup_sample_audit':audit,'sample_audit':audit,'warmup_wire_framing':{'content-length':n},'wire_framing':{'content-length':n},'warmup_upstream_requests':n,'upstream_requests':n,'all_upstream_requests':2*n,'all_upstream_connections':2,'warmup_fixture_tcp_accepts':2,'fixture_tcp_accepts':1,'all_fixture_tcp_accepts':4,'upstream_health_requests':2,'unexpected_fixture_requests':0,'new_connections':1,'warmup_new_connections':1,'downstream_new_connections':1,'warmup_downstream_new_connections':1,'p50_us':100,'p99_us':120,'ttfb_p50_us':50,'ttfb_p99_us':80,'log_level':'critical','go_runtime':{'num_cpu':4,'gomaxprocs':4,'explicit_gomaxprocs':False},'owned_backend_exited':True,'backend_processes':None,'backend_resources':None,'frame_metrics':None,'process_hz':100,'measure_start_unix_ns':1000000000,'measure_end_unix_ns':16000000000,'driver_process':pair(1,0,1,1)}
 if e['server']!=D:
  count=1 if e['server']==PG else 5
  pairs=[]
  for p in range(count):
   pairs.append(pair(2+p,1 if p==0 else 2,10+p,0))
  r['backend_processes']=pairs;r['backend_resources']={'cpu_ticks':count,'cpu_percent':count/15,'rss_sum_after_kib':count*10,'rss_sum_before_kib':count*10,'pss_sum_before_kib':None,'pss_sum_after_kib':None,'vmhwm_sum_upper_bound_kib':count*20,'fds_after':count*4}
  if e['server']==PG:r['frame_metrics']={'pulsegate_proxy_body_frame_peak_bytes':10,'pulsegate_proxy_body_frame_bytes':0,'pulsegate_output_buffer_bytes':0,'pulsegate_upstream_pool_waiters':0}
 return r
class Gate(unittest.TestCase):
 def setUp(self):self.rows=[row(x) for x in make_plan()]
 def test_valid(self):
  r=evaluate(self.rows);self.assertTrue(r['stable']);self.assertIsNone(r['a35_overall_pass'])
 def test_incomplete(self):
  with self.assertRaises(ValueError):evaluate(self.rows[:-1])
 def test_reorder(self):
  self.rows[0],self.rows[1]=self.rows[1],self.rows[0]
  with self.assertRaises(ValueError):evaluate(self.rows)
 def test_low_slow_direct(self):
  self.rows[-1]['behavior']='reuse'
  with self.assertRaises(ValueError):evaluate(self.rows)
 def test_warm_error(self):
  self.rows[0]['warmup_counts']={**self.rows[0]['warmup_counts'],'transport':1}
  with self.assertRaises(ValueError):evaluate(self.rows)
 def test_missing_ttfb(self):
  self.rows[0]['sample_audit']={**self.rows[0]['sample_audit'],'missing_ttfb':1}
  with self.assertRaises(ValueError):evaluate(self.rows)
 def test_slow_pace_ratio_not_capacity(self):
  g=evaluate(self.rows)['groups'][-1];self.assertEqual(g['group'],6);self.assertIsNone(g['proxy_near_direct_capacity']);self.assertTrue(all(x==Q(1) for x in g['slow_reader_paced_completion_ratio_vs_direct'].values()))
 def test_ttfb_greater_than_full(self):
  self.rows[0]['ttfb_p99_us']=121
  with self.assertRaises(ValueError):evaluate(self.rows)
 def test_missing_base_error_counter(self):
  self.rows[0]['counts']={k:x for k,x in self.rows[0]['counts'].items() if k!='transport'}
  with self.assertRaises(ValueError):evaluate(self.rows)
 def test_fixture_counter_tamper(self):
  self.rows[0]['all_fixture_tcp_accepts']=1
  with self.assertRaises(ValueError):evaluate(self.rows)
 def test_driver_capture_overlaps_measurement(self):
  a=self.rows[0]['driver_process']['before'];a['read_start_unix_ns']=1000000000;a['read_end_unix_ns']=1005000000
  with self.assertRaises(ValueError):evaluate(self.rows)
 def test_backend_enclosing_gap_exceeded(self):
  a=next(r for r in self.rows if r['server']=='nginx-streaming')['backend_processes'][-1]['after'];a['read_start_unix_ns']=16250000000;a['read_end_unix_ns']=16255000000
  with self.assertRaises(ValueError):evaluate(self.rows)
 def test_capture_duration_or_clock_mismatch(self):
  self.rows[0]['driver_process']['after']['read_elapsed_ns']=100000001
  with self.assertRaises(ValueError):evaluate(self.rows)
 def test_worker_parent_mismatch(self):
  p=next(r for r in self.rows if r['server']=='nginx-streaming')['backend_processes'][-1];p['before']['parent_pid']=1;p['after']['parent_pid']=1
  with self.assertRaises(ValueError):evaluate(self.rows)
 def test_omit_worker(self):
  next(r for r in self.rows if r['server']=='nginx-streaming')['backend_processes'].pop()
  with self.assertRaises(ValueError):evaluate(self.rows)
 def test_drift_boundary(self):
  for r in self.rows[9:12]:r['p99_us']=144
  g=evaluate(self.rows);self.assertFalse(g['groups'][0]['direct_stable']);self.assertFalse(g['stable'])
 def test_width_boundary(self):
  self.rows[3]['p50_us']=120;self.rows[3]['p99_us']=144;g=evaluate(self.rows);self.assertFalse(g['groups'][0]['repeat_stable'])
if __name__=='__main__':unittest.main(verbosity=2)
