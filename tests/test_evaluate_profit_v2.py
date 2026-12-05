import importlib.util, tempfile, unittest, csv
from pathlib import Path
spec=importlib.util.spec_from_file_location('profit_eval',Path(__file__).resolve().parents[1]/'scripts/evaluate_profit_v2.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
def fixture():
    dates=['20251103','20251104','20251105'];es=[];ps=[];gs=[]
    for j,d in enumerate(dates):
        for i,c in enumerate(['000001.SZ','000002.SZ']):
            closed=i==0;after=j==2 and i==0
            e=dict(date=d,ts_code=c,name=c,fill_label=int(closed),fill_known_date=d,net_known_date='20270101' if after else d,net_return=.02 if closed else None,status='CLOSED' if closed else 'T_OPEN_LIMIT_BROKE',promotion_label=int(closed),promotion_known_date=d)
            p=dict(date=d,ts_code=c,order_score=[.02,-.01][i],profit_rank=i+1);g=dict(p,gate_ready=j>0,eligible_trade=bool(j>0 and i==0),calibrated_score=(.01 if closed else -.02) if j else None)
            es.append(e);ps.append(p);gs.append(g)
    return es,ps,gs
class EvaluateProfitV2Test(unittest.TestCase):
    def test_common_maturity_random_and_abstention(self):
        es,ps,gs=fixture();b=m.build(es,ps,ps,ps,gs,'20261204');o=m.compute(b,draws=20)
        self.assertEqual(o['fully_mature_calendar']['excluded'],['20251105'])
        self.assertEqual(o['selected']['v2_all']['closed'],2);self.assertEqual(o['selected']['v2_all']['known_unfilled'],3);self.assertEqual(o['selected']['v2_all']['pending_exit'],1)
        c=o['comparison']['all_mature_dates']['common'];self.assertAlmostEqual(c['v2_gate']['net_per_common_slot'],.02/4);self.assertAlmostEqual(c['v2_gate']['matched_random_net_per_common_slot'],.01/4)
        self.assertIsNone(c['cash']['mean_closed']);self.assertEqual(c['cash']['net_per_common_slot'],0)
        self.assertEqual(o['gate_readiness']['ready_mature_days'],1)
        self.assertEqual(o['selected']['v2_all']['promotion_known'],6)
    def test_detect_source_mismatch_and_reject_false_gate(self):
        es,ps,gs=fixture()
        with self.assertRaises(ValueError):m.build(es,ps[:-1],ps,ps,gs,'20261204')
        damaged=[dict(v) for v in gs];damaged[1]['eligible_trade']=True
        with self.assertRaises(ValueError):m.build(es,ps,ps,ps,damaged,'20261204')
        with self.assertRaises(ValueError):m.keyed(es+[es[0]])
    def test_known_no_fill_versus_no_label(self):
        self.assertEqual(m.execution({'fill_label':0,'fill_known_date':'20251201'},'20251201'),('unfilled',0.))
        self.assertEqual(m.execution({'fill_label':0,'fill_known_date':'20260102'},'20251201'),('pending_entry',None))
        es,ps,gs=fixture();b=m.build(es,ps,ps,ps,gs,'20261204')
        c=m.compute(b,draws=2)['score_bias']['v2_all']['all_with_score'];self.assertEqual(c['n'],5);self.assertAlmostEqual(c['realized_per_known_order'],.04/5)
    def test_seeded_paired_blocks_and_daily_export(self):
        a=m.block_ci([(1,2)]*21,sims=10);self.assertEqual(a['low'],.5);self.assertEqual(a['high'],.5);self.assertEqual(a,m.block_ci([(1,2)]*21,sims=10))
        es,ps,gs=fixture();b=m.build(es,ps,ps,ps,gs,'20261204')
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'latest.csv';r=m.latest_csv(b,p);self.assertEqual(r['candidates'],2)
            with p.open(encoding='utf-8-sig') as f:cs=list(csv.DictReader(f))
            self.assertEqual(cs[0]['raw_positive_top10'],'1');self.assertEqual(cs[1]['eligible_trade'],'0');self.assertNotIn('net_return',cs[0])
if __name__=='__main__':unittest.main()
