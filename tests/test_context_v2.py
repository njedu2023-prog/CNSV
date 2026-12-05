"""Time-of-knowledge tests for D tape and historical feedback features."""
import copy
import math
import unittest
from dc30.context_v2 import CONTEXT_FEATURES, build_context_rows, frozen_day, local_tape

DS=["20260105","20260106","20260107","20260108","20260109","20260112","20260113","20260114","20260115"]
def row(n=0,d=0,last=22,ratio=2):
    return dict(date=DS[d],ts_code=f"{n:06d}.SZ",features=dict(d_one_price_up=0,d_open_times=1,
           last_seal_minutes_from_0930=last,seal_amount_log1p_10k_cny=math.log1p(ratio),
           traded_amount_log1p_10k_cny=math.log1p(10)))
def cohort(n=25):
    a=[row(i) for i in range(n)]
    for t in a:
        t.update(promotion_label=0,promotion_known_date=DS[1],fill_label=1,exit_date=DS[3],
                 net_known_date=DS[3],U=DS[2],net_return=-.11,delay_sessions=1,delay_minutes_in_session=False)
    return a
def extract(rs, cal=DS):
    return {(v['date'],v['ts_code']):v['features'] for v in build_context_rows(rs,cal)}

class TestContextV2(unittest.TestCase):
    def test_d_tape_peer_denominators_and_ties(self):
        r=[row(i,last=x,ratio=y) for i,(x,y) in enumerate([(15,1),(15,1),(320,3),(None,0)])]
        r[3]['features']['d_open_times']=None
        r[3]['features']['seal_amount_log1p_10k_cny']=None
        f=[t for _,t,_ in local_tape(r)]
        self.assertAlmostEqual(f[0]['ctx_d_late_seal_rate'],1/3)
        self.assertEqual(f[0]['ctx_d_reopen_rate'],1)
        self.assertEqual(f[0]['ctx_rel_last_seal_early'],.75)
        self.assertEqual(f[0]['ctx_rel_seal_to_amount'],.25)
        self.assertIsNone(f[-1]['ctx_rel_last_seal_early'])
        self.assertIsNone(f[-1]['ctx_rel_seal_to_amount'])
        self.assertEqual(f[2]['ctx_rel_seal_to_amount'],1)

    def test_delay_cost_only_after_exit_own_labels_excluded(self):
        rs=cohort()+[row(i+30,i) for i in range(1,6)]
        vals=extract(rs)
        for i in range(1,3):
            v=vals[DS[i],f"{i+30:06d}.SZ"]
            self.assertEqual(v['ctx_5d_promotion_rate'],0)
            self.assertIsNone(v['ctx_5d_failed_net_mean'])
        v=vals[DS[3],"000033.SZ"]
        self.assertAlmostEqual(v['ctx_5d_failed_net_mean'],-.11)
        self.assertEqual(v['ctx_5d_failed_loss9_rate'],1)
        self.assertEqual(v['ctx_5d_exit_delay_rate'],1)
        self.assertAlmostEqual(v['ctx_20d_sealbin_failed_net_mean'],-.11)
        self.assertIsNone(vals[DS[0],"000001.SZ"]['ctx_5d_promotion_rate'])

    def test_future_target_information_and_append_do_not_change_d(self):
        base=cohort()+[row(40,2)]
        y=extract(base)
        changed=copy.deepcopy(base)
        for r in changed[:-1]:
            r['net_return']=.50;r['delay_sessions']=8
        changed[-1].update(promotion_label=1,promotion_known_date=DS[3])
        changed.append(row(41,7))
        later=extract(changed)
        self.assertEqual(y[DS[2],"000040.SZ"],later[DS[2],"000040.SZ"])

    def test_calendar_zero_signal_sessions_expire_feedback(self):
        rs=cohort()+[row(80,8)]
        v=extract(rs)[DS[8],"000080.SZ"]
        self.assertIsNone(v['ctx_5d_promotion_rate'])
        self.assertIsNone(v['ctx_5d_closed_net_mean'])
        self.assertAlmostEqual(v['ctx_20d_sealbin_failed_net_mean'],-.11)

    def test_null_and_cold_start_not_zero(self):
        r=cohort(4)+[row(30,4,last=None)]
        x=extract(r)[DS[4],"000030.SZ"]
        self.assertIsNone(x['ctx_5d_promotion_rate'])
        self.assertIsNone(x['ctx_20d_sealbin_failed_net_mean'])
        self.assertEqual(set(x),set(CONTEXT_FEATURES))

    def test_frozen_subset_fails_when_known_pool_size_is_larger(self):
        t=row()
        t['features']['d_day_firstboards_log1p']=math.log1p(8)
        with self.assertRaisesRegex(ValueError,'incomplete D cohort'):
            list(frozen_day(DS[0],[t],[],DS))

    def test_reject_duplicate_or_backdating(self):
        r=cohort(1)
        with self.assertRaises(ValueError):extract(r+r)
        r[0]['exit_date']=DS[0]
        with self.assertRaises(ValueError):extract(r)
        r=cohort(1)
        with self.assertRaises(ValueError):extract(r,[DS[0],DS[2],DS[3]])

    def test_frozen_day_matches_historical_replay_ignores_today_labels(self):
        historical=cohort();t=row(55,3)
        ref=extract(historical+[t])[DS[3],t['ts_code']]
        fake={**t,'promotion_label':1,'promotion_known_date':DS[0],'net_return':9999,'exit_date':DS[2]}
        got=list(frozen_day(DS[3],[fake],historical+[row(9,7)],DS))
        self.assertEqual(len(got),1)
        self.assertEqual(ref,{k:got[0]['features'][k] for k in CONTEXT_FEATURES})
        self.assertEqual(set(got[0]),{'date','ts_code','features'})
        self.assertEqual(got[0]['features']['stock_promotion_prior'],.4)
if __name__=='__main__':unittest.main()
