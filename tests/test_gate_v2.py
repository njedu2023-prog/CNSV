import copy
import unittest
from dc30.gate_v2 import Gate,apply_gate,order_outcome,run,state_for_date

class GateTests(unittest.TestCase):
    def test_hidden_late_losses_and_no_fills(self):
        cfg=Gate(252,1,1,1,2); days=['20260102','20260105','20260106']
        errs={'20260102':[('20260112',.50),('20260105',.01)],'20260105':[('20260106',.03)]}
        a=state_for_date('20260107',days,errs,cfg)
        self.assertTrue(a['gate_ready']);self.assertEqual(a['known_slots'],2)
        self.assertAlmostEqual(a['mean_overprediction'],.02);self.assertAlmostEqual(a['haircut'],.03)
        b=dict(date='20260107',profit_rank=1,order_score=.029)
        self.assertFalse(apply_gate(b,a)['eligible_trade'])
        self.assertTrue(apply_gate(dict(b,order_score=.031),a)['eligible_trade'])
        self.assertFalse(apply_gate(dict(b,profit_rank=11,order_score=.1),a)['eligible_trade'])
        self.assertEqual(order_outcome(dict(date='20260102',fill_label=0,fill_known_date='20260105')),('20260105',0.))
        self.assertIsNone(order_outcome(dict(date='20260102',fill_label=1,fill_known_date='20260105')))
    def test_invariant_to_future_and_cold_start(self):
        ds=['202602%02d'%v for v in range(1,9)]
        rows=[dict(date=d,ts_code='a',profit_rank=1,order_score=.01) for d in ds[:6]]
        ledger=[dict(r,fill_label=1,fill_known_date=ds[i+1],exit_date=ds[i+2],net_return=.008) for i,r in enumerate(rows)]
        cfg=Gate(50,1,1,1,2)
        out,a=run(rows,ledger,cfg,next_date=ds[6])
        other=copy.deepcopy(ledger);other[2]['net_return']=-.2
        _,b=run(rows,other,cfg)
        for d in ds[:5]:self.assertEqual(a[d],b[d])
        self.assertFalse(a[ds[0]]['gate_ready']);self.assertTrue(a[ds[6]]['gate_ready'])
        self.assertFalse(out[0]['eligible_trade']);self.assertIsNone(out[0]['calibrated_score'])
        with self.assertRaises(ValueError):apply_gate(rows[1],a[ds[0]])
    def test_bad_rank_or_known_date(self):
        r=dict(date='20260102',ts_code='a',profit_rank=2,order_score=.02)
        with self.assertRaises(ValueError):run([r],[r])
        with self.assertRaises(ValueError):order_outcome(dict(r,fill_label=0,fill_known_date=r['date']))
