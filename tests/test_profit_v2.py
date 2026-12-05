import datetime as dt
import unittest
from copy import deepcopy
from dataclasses import replace
import numpy as np
from threadpoolctl import threadpool_limits
from dc30.profit_v2 import ConfigV2,HEADS,FORMAT,infer_day,prepare,training_masks,run

def make():
    z=[]
    for y in (2021,2022):
        for mo in (1,4,7,10):
            for n in range(5):
                d=dt.date(y,mo,5+n*3);st=lambda i:(d+dt.timedelta(days=i)).strftime('%Y%m%d')
                for c in range(12):
                    prom=int((c+n)%4==0);fill=int((n+c)%5!=0)
                    ret=(.10+(-.8 if c==0 else .002*c) if prom else -.02-.01*n) if fill else None
                    z.append(dict(date=st(0),ts_code=f'{c:06d}.SZ',features={'d_open_gap':None if c==1 else (.05-.02*c),'ctx_d_reopen_rate':n/5},
                             promotion_label=prom,promotion_known_date=st(1),fill_label=fill,fill_known_date=st(1),
                             net_return=ret,exit_date=st(2) if fill else None))
    return z
NAMES=['d_open_gap','ctx_d_reopen_rate']
CFG=replace(ConfigV2(),classifier_iterations=4,regressor_iterations=4,min_head_dates=2,min_classifier_rows=5,min_return_rows=3,classifier_min_leaf=3,regressor_min_leaf=3)

class V2Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows=make()
        with threadpool_limits(limits=1):
            cls.p,cls.fs,cls.b=run(cls.rows,NAMES,as_of='20221231',target_start='20220101',cfg=CFG)
    def test_exact_conditional_mix_uses_buyable_probability(self):
        b=dict(format=FORMAT,quarter=20224,first_eligible_signal='20221005',features=['d_open_gap'],heads={k:dict(kind='constant',value=x) for k,x in zip(HEADS,[.93,.4,.1,.20,-.05])})
        rows=[dict(date='20221006',ts_code=c,features={'d_open_gap':0},net_return=9.9,promotion_label=1) for c in ['B','A']]
        z=infer_day(b,rows,'20221006')
        self.assertAlmostEqual(z[0]['order_score'],.4*(.1*.2+.9*(-.05)))
        self.assertAlmostEqual(z[0]['p_promotion'],.93)
        self.assertEqual([r['ts_code'] for r in z],['A','B'])
        self.assertEqual([r['promotion_rank'] for r in z],[1,2])
    def test_branch_maturity_and_label_partition(self):
        a=prepare(self.rows,NAMES,'20221231')
        p,f,pf,s,t=training_masks(a,20220405)
        self.assertFalse((s&t).any());self.assertTrue(np.all(a['f'][s|t]==1))
        self.assertTrue(np.all(a['p'][s]==1));self.assertTrue(np.all(a['p'][t]==0))
        self.assertTrue(np.all(a['rk'][s|t]<20220405))
        for fold in self.fs:
            for meta in fold['training'].values():
                self.assertLess(meta['latest_label_available'],fold['training_cut_before'])
    def test_delayed_exit_at_quarter_never_fits(self):
        r=deepcopy(next(x for x in self.rows if x['fill_label']==1 and x['promotion_label']==1))
        r['exit_date']='20220405';a=prepare([r],NAMES,'20221231')
        self.assertEqual([bool(m[0]) for m in training_masks(a,20220405)],[True,True,True,False,False])
        self.assertTrue(training_masks(a,20220705)[3][0])
    def test_inference_unchanged_by_unavailable_last_quarter_labels(self):
        rows=deepcopy(self.rows)
        for r in rows:
            if r['date']>='20221001':
                r['promotion_label']=1-r['promotion_label']
                if r['fill_label']==1:r['net_return']=-.98
        with threadpool_limits(limits=1):p,_,_=run(rows,NAMES,as_of='20221231',target_start='20220101',cfg=CFG)
        self.assertEqual(p,self.p)
    def test_standalone_replication_and_leak_guard(self):
        d=self.p[-1]['date']
        today=[{'date':r['date'],'ts_code':r['ts_code'],'features':r['features']} for r in self.rows if r['date']==d]
        self.assertEqual(infer_day(self.b,today,d,12),sorted([r for r in self.p if r['date']==d],key=lambda r:r['profit_rank']))
        with self.assertRaises(ValueError):infer_day(self.b,today,d,13)
        with self.assertRaises(ValueError):infer_day(self.b,today,'20220107')
        today[0]['features']={**today[0]['features'],'exit_price':3.0}
        with self.assertRaises(ValueError):infer_day(self.b,today,d)
    def test_unclipped_branch_tails_and_complete_ranks(self):
        self.assertTrue(any(z['training']['return_if_promoted']['raw_training_min']<-.5 for z in self.fs))
        for fold in self.fs:
            for b in ['return_if_promoted','return_if_not_promoted']:
                self.assertEqual(fold['training'][b]['clipped_count'],0)
        for date in {r['date'] for r in self.p}:
            items=[r for r in self.p if r['date']==date]
            for key in ['profit_rank','promotion_rank']:
                self.assertEqual(sorted(r[key] for r in items),list(range(1,13)))
