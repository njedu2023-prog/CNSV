"""Offline tests of data policy, target alignment and as-of-D reconstruction."""
import json
import math
import tempfile
import unittest
from pathlib import Path
from scripts import build_firstboard_dataset as db


def inputs():
    e=dict(date="20260105",ts_code="000001.SZ",next_date="20260106",outcome="LIMIT_UP",d_day_type="ONE_PRICE_UP")
    t=dict(D=e["date"],date=e["date"],ts_code=e["ts_code"],T=e["next_date"],U="20260107",status="CLOSED",
           entry_price=20.5,net_return=.0155,gross_return=.0200,exit_date="20260109",entry_ST=False)
    return e,t


class TestFirstBoardDataset(unittest.TestCase):
    def test_eligibility_and_outcomes_are_separate(self):
        e,t=inputs()
        y=db.labels(e,t)
        self.assertEqual((y["promotion_label"],y["promotion_known_date"],y["fill_label"],y["net_known_date"]),
                         (1,"20260106",1,"20260109"))
        t.update(status="T_ONE_PRICE_UP",entry_price=None,exit_date=None,net_return=None,gross_return=None)
        y=db.labels(e,t)
        self.assertEqual((y["promotion_label"],y["fill_label"],y["net_return"]), (1,0,None))
        t["status"]="T_SUSPENDED";e["outcome"]="SUSPENDED"
        y=db.labels(e,t)
        self.assertEqual((y["promotion_label"],y["promotion_known_date"],y["fill_label"],y["fill_known_date"]),
                         (None,None,0,"20260106"))
        t["status"]="T_MISSING";e["outcome"]="MISSING"
        y=db.labels(e,t)
        self.assertEqual((y["promotion_label"],y["fill_label"],y["fill_known_date"]),(None,None,None))
        t["status"]="T_PENDING";e["outcome"]="PENDING"
        self.assertIsNone(db.labels(e,t)["entry_ST"])

    def test_order_and_fee(self):
        e,t=inputs()
        t["exit_date"]="20260106"
        with self.assertRaises(ValueError): db.labels(e,t)
        t["exit_date"]="20260108";t["net_return"]=.02
        with self.assertRaises(ValueError): db.labels(e,t)
        e,t=inputs();t["U"]=t["T"]
        with self.assertRaises(ValueError):db.labels(e,t)

    def test_d_only_features_and_units(self):
        e,t=inputs()
        m=dict(d_open=11,d_high=11,d_low=11,d_close=11,ret_5d=0.5)
        p=dict(five_year_stock_prior_rate=.4)
        s=dict(close=11,up_limit=11,pre_close=10)
        liq=dict(trade_date=e["date"],first_time="92500",last_time="13:00:00",open_times=0,
                 turnover_ratio=15.3,fd_amount=10000,amount=100000)
        f=db.tape(e,m,p,s,liq,10)
        self.assertAlmostEqual(f["d_open_gap"],.10)
        self.assertEqual(f["first_seal_minutes_from_0930"],-5)
        self.assertEqual(f["last_seal_minutes_from_0930"],210)
        self.assertEqual(f["turnover_fraction"],.153)
        self.assertEqual(f["seal_amount_log1p_10k_cny"],math.log(2))
        self.assertEqual(f["d_open_times"],0)
        self.assertIsNone(db.tape(e,m,p,s,{},10)["d_open_times"])
        e["outcome"]="DOWN";e["next_open"]=0;liq["next_open"]=1e15
        self.assertEqual(db.tape(e,m,p,s,liq,10),f)
        liq["trade_date"]=t["T"]
        with self.assertRaises(ValueError):db.tape(e,m,p,s,liq,10)

    def test_portable_cache_has_no_results(self):
        good=dict(date="20260105",ts_code="000001.SZ",name="示例",features={k:None for k in db.FEATURES})
        db.verified_cache(good)
        with self.assertRaises(ValueError):db.verified_cache({**good,"T":"20260106"})
        good["features"]["future_return"]=0
        with self.assertRaises(ValueError):db.verified_cache(good)

    def test_prior_does_not_observe_own_outcome(self):
        e,t=inputs()
        later={**e,"date":"20260106","next_date":"20260107","outcome":"DOWN"}
        pri={db.key(e):dict(five_year_stock_prior_rate=.4,five_year_stock_prior_samples_log=0,five_year_recent_20d_rate=.5)}
        self.assertEqual(db.audit_priors(db.index([e]),pri),1)
        n,h=1,1
        stage=(h+20*(h+1)/(n+2))/(n+20)
        venue=(h+20*stage)/(n+20)
        pri[db.key(later)]=dict(five_year_stock_prior_rate=3/6,five_year_stock_prior_samples_log=math.log(2),
                                five_year_recent_20d_rate=(1+10*venue)/11)
        self.assertEqual(db.audit_priors(db.index([e,later]),pri),2)
        e["outcome"]="DOWN"
        with self.assertRaises(ValueError):db.audit_priors(db.index([e,later]),pri)

    def test_writer_hash_stable_and_duplicate_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            hashes=[]
            for name in ("x.gz","y.gz"):
                p=Path(tmp)/name
                with db.writer(p) as f:db.dump(f,{"x":1})
                self.assertEqual(list(db.lines(p)),[{"x":1}]);hashes.append(db.digest(p))
            self.assertEqual(hashes[0],hashes[1])
        e,_=inputs()
        with self.assertRaises(ValueError):db.index([e,e])


if __name__=="__main__":unittest.main()
