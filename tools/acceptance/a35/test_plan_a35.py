import collections,unittest
from pathlib import Path
import plan_a35 as p
class Matrix(unittest.TestCase):
 def test_counts(self):
  rows=p.make_plan();self.assertEqual(len(rows),78);self.assertEqual([x['sequence'] for x in rows],list(range(1,79)))
  self.assertEqual(collections.Counter(x['server'] for x in rows),{'direct':36,'pg':18,'nginx-streaming':18,'nginx-buffered':6})
 def test_groups_and_order(self):
  for g,spec in enumerate(p.GROUPS,1):
   r=[x for x in p.make_plan() if x['group']==g];self.assertEqual(len(r),12 if g<5 else 15)
   self.assertEqual([x['phase'] for x in r[:3]],['direct-before']*3);self.assertEqual([x['phase'] for x in r[-3:]],['direct-after']*3)
   self.assertTrue(all((x['bytes'],x['clients'],x['behavior'])==spec for x in r))
   order=[x['server'] for x in r[3:-3]];self.assertEqual(order,[p.PG,p.NS,p.NS,p.PG,p.PG,p.NS] if g<5 else [p.PG,p.NS,p.NB,p.NB,p.PG,p.NS,p.NS,p.NB,p.PG])
 def test_slow_direct(self):
  r=[x for x in p.make_plan() if x['group']==6 and x['server']==p.D];self.assertEqual(len(r),6);self.assertTrue(all(x['behavior']=='slow-reader' and x['slow_reader_bytes_per_second']==524288 for x in r))
 def test_fixed_timing(self): self.assertTrue(all(x['warmup_seconds']==5 and x['measure_seconds']==15 and x['workers']==4 for x in p.make_plan()))
class Render(unittest.TestCase):
 def setUp(self):self.t=Path(p.__file__).with_name('nginx.conf.in').read_text()
 def test_buffer_single_variable(self):
  a=p.render(self.t,6,p.NS,18080,19001);b=p.render(self.t,6,p.NB,18080,19001);self.assertEqual(a.replace('proxy_buffering off;','proxy_buffering on;'),b)
  for token in ('proxy_max_temp_file_size 0;','proxy_cache off;','proxy_next_upstream off;','listen 127.0.0.1:18080;','worker_processes 4;','keepalive 2;','max_conns=100;','access_log off;','sendfile off;','tcp_nopush off;'):self.assertIn(token,a)
 def test_single_client(self):
  a=p.render(self.t,1,p.NS,18080,19001);self.assertIn('max_conns=1;',a);self.assertIn('keepalive 1;',a)
 def test_invalid_args(self):
  for v in [(1,p.NB,18080,19000),(1,p.NS,18080,18080),(1,p.NS,80,19000),(7,p.NS,18080,19000),(1,p.PG,18080,19000),(1,p.NS,'0.0.0.0:80',19000)]:
   with self.subTest(v=v),self.assertRaises(ValueError):p.render(self.t,*v)
 def test_unknown_placeholder(self):
  with self.assertRaises(ValueError):p.render(self.t+'{{UNKNOWN}}',5,p.NS,18080,19000)
if __name__=='__main__':unittest.main(verbosity=2)
