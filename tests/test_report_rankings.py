import importlib.util
import unittest
from pathlib import Path
p=Path(__file__).resolve().parents[1]/'scripts/report_rankings.py'
s=importlib.util.spec_from_file_location('report_rankings',p);m=importlib.util.module_from_spec(s);s.loader.exec_module(m)
class ReportTest(unittest.TestCase):
    def test_pending_is_not_a_loss(self):
        g={'20260101':[dict(r=i,fill_label=f,fill_known_date=fd,net_return=a,exit_date=ed,promotion_label=None,promotion_known_date=None) for i,f,fd,a,ed in [(1,1,'20260102',.10,'20260103'),(2,0,'20260102',None,None),(3,1,'20260102',-.30,'20260106'),(4,None,None,None,None)]]}
        r=m.measures(g,lambda v:True,'20260105');self.assertEqual((r['closed'],r['no_fill'],r['pending_entry'],r['pending_exit']),(1,1,1,1));self.assertAlmostEqual(r['realized_per_resolved_slot'],.05)
        self.assertAlmostEqual(r['mean_closed'],.10);self.assertAlmostEqual(r['lift_vs_matched_random'],0)
    def test_same_day_random_weights(self):
        def v(i,x):return dict(rank=i,fill_label=1,fill_known_date='20260101',net_return=x,exit_date='20260102',promotion_label=0,promotion_known_date='20260101')
        g={'1':[v(1,.1),v(2,.3)],'2':[v(1,-.4)]};r=m.measures(g,lambda t:t['rank']==1,'20260105')
        self.assertAlmostEqual(r['matched_random_mean_closed'],-.1);self.assertAlmostEqual(r['mean_closed'],-.15)
