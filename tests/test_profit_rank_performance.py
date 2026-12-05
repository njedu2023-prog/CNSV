import importlib.util
import unittest
from pathlib import Path
p=Path(__file__).resolve().parents[1]/'scripts/profit_rank_performance.py'
spec=importlib.util.spec_from_file_location('dc30_rank_perf',p)
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)

class RankPerformance(unittest.TestCase):
    def test_completed_only_and_each_slot(self):
        rows=[];pred=[]
        for d,c,r,fill,net,ex in [('20220103','A',1,1,.03,'20220106'),('20220103','B',2,1,.0,'20220106'),('20220104','B',1,0,None,None),('20220104','A',2,1,-.01,'20220106'),('20220105','A',1,1,.24,'20220112')]:
            rows.append(dict(date=d,ts_code=c,fill_label=fill,fill_known_date='20220106',net_return=net,exit_date=ex))
            pred.append(dict(date=d,ts_code=c,profit_rank=r))
        s=m.calculate(pred,rows,'20220103','20220111',k=2)
        self.assertEqual(s['scored_days'],3);self.assertEqual(s['ranks']['1']['candidates'],3)
        self.assertEqual(s['ranks']['1']['states'],{'closed':1,'no_fill':1,'pending_exit':1})
        self.assertAlmostEqual(s['ranks']['2']['median_net_return'],-.005)
        self.assertEqual(s['ranks']['2']['wins'],0);self.assertEqual(s['all']['closed'],3)
        self.assertEqual(s['all']['worst_occurrences'][0]['ts_code'],'A')
        self.assertEqual(len(m.table(s).splitlines()),5)
    def test_warmup_and_missing_ranks(self):
        e=dict(date='20220103',ts_code='X',fill_label=None,fill_known_date=None)
        p=dict(date='20220103',ts_code='X',profit_rank=None)
        self.assertEqual(m.calculate([p],[e],'20220103','20220104')['unscored_days'],1)
        with self.assertRaises(ValueError):m.calculate([p|{'profit_rank':2}],[e],'20220103','20220104')
        with self.assertRaises(ValueError):m.calculate([],[e],'20220103','20220104')
