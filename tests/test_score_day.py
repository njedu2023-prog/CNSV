import unittest
from dc30.models import quarter
from dc30.score_day import infer
import numpy as np

class Pred:
    def predict(self,x):
        return x[:,0]/100 - .02

class ScoreDayTest(unittest.TestCase):
    def setUp(self):
        self.bundle={'quarter':quarter(20261204),'features':['volatility_20d'],'config':{'top_k':10},
                     'promotion_classifier':{'smoothed_constant':.3},'fill_classifier':{'smoothed_constant':.8},
                     'conditional_regressor':Pred()}
        self.pool=[dict(date='20261204',ts_code=c,features={'volatility_20d':v},net_return=f) for c,v,f in [('A',1,111),('B',5,222)]]
    def test_only_reads_d_tape(self):
        r=infer(self.bundle,self.pool,'20261204')
        self.assertEqual([x['ts_code'] for x in r],['B','A'])
        self.assertAlmostEqual(r[0]['order_score'],.024)
        for x in self.pool:x['net_return']=-999
        self.assertEqual(infer(self.bundle,self.pool,'20261204'),r)
    def test_quarter_and_cohort_checks(self):
        with self.assertRaises(ValueError):infer(self.bundle,self.pool,'20270104')
        with self.assertRaises(ValueError):infer(self.bundle,self.pool+self.pool,'20261204')
        with self.assertRaises(ValueError):infer(self.bundle,[dict(date='20261204',ts_code='B',features={'next_close':99})],'20261204')
