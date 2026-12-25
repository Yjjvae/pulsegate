#!/usr/bin/env python3
import unittest
from render_worker import render
from browser_contract import GateError,IMAGE
class Render(unittest.TestCase):
 def test_security_fields(self):
  w=render("direct",1000,1000,"1"*64,120,"private")["services"]["browser"]
  self.assertEqual(w["image"],"mcr.microsoft.com/playwright/python@"+IMAGE)
  self.assertTrue(w["read_only"]); self.assertFalse(w["privileged"])
  self.assertEqual(w["cap_drop"],["ALL"]);self.assertEqual(w["networks"],["private"])
  for k in ("ports","network_mode","pid","cap_add","devices"):
   self.assertNotIn(k,w)
  self.assertEqual(w["pull_policy"],"never");self.assertEqual(w["ipc"],"private")
  self.assertEqual([v["read_only"] for v in w["volumes"]],[True,True,False])
  self.assertTrue(all(v["bind"]=={"create_host_path":False} for v in w["volumes"]))
  self.assertEqual(w["command"],["direct","1"*64,"120"])
 def test_bad_args(self):
  for a in [("direct",0,1000,"a"*64,120,"private"),("proxy",1000,0,"a"*64,120,"private"),
            ("proxy",1000,1000,"hash",120,"private"),("bad",1000,1000,"a"*64,120,"private"),
            ("proxy",1000,1000,"a"*64,301,"private"),("proxy",1000,1000,"a"*64,120,"host,other")]:
   with self.subTest(a=a),self.assertRaises(GateError):render(*a)
if __name__=="__main__":unittest.main(verbosity=2)

