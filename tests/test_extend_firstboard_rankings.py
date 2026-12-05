import collections
import copy
import gzip
import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
from extend_firstboard_rankings import PKEYS, recompute_priors, verify_table, write_lines

def row(d,code,hit,when):
    return {"date":d,"ts_code":code,"promotion_label":hit,"promotion_known_date":when,
            "features":dict.fromkeys(PKEYS)}

class ExtendTests(unittest.TestCase):
    def test_same_day_future_label_cannot_change_own_prior(self):
        data=[row("20211201","000001.SZ",1,"20211202"),row("20211202","000001.SZ",0,"20211203"),
              row("20211203","000001.SZ",None,None),row("20211206","600001.SH",None,None)]
        alternate=copy.deepcopy(data);alternate[1]["promotion_label"]=1
        recompute_priors(data);recompute_priors(alternate)
        self.assertEqual(data[1]["features"],alternate[1]["features"])
        self.assertAlmostEqual(data[1]["features"]["stock_promotion_prior"],3/6)
        self.assertAlmostEqual(data[2]["features"]["stock_promotion_prior"],3/7)
        self.assertNotEqual(data[2]["features"],alternate[2]["features"])
        self.assertEqual(data[3]["features"]["stock_promotion_prior"],2/5)
        recompute_priors(data,compare=True)
    def test_release_can_be_on_non_candidate_day(self):
        data=[row("20211201","000001.SZ",1,"20211202"),row("20211203","000001.SZ",None,None)]
        recompute_priors(data);self.assertEqual(data[1]["features"]["stock_promotion_prior"],3/6)
    def test_bad_dates_and_complete_ranks(self):
        with self.assertRaises(ValueError):
            recompute_priors([row("20211203","000001.SZ",1,"20211203")])
        z=dict(status="SCORED",profit_rank=1,promotion_rank=1,baseline_rank=1,date="20211203",ts_code="1.SZ")
        self.assertIn("20211203",verify_table([z]))
        with self.assertRaises(ValueError):verify_table([z,dict(z,ts_code="2.SZ")])
        with self.assertRaises(ValueError):verify_table([dict(z,status="WARMUP")])
    def test_copy_of_published_bytes_including_whitespace(self):
        lines=[b'{"a":1}\n',b'{"b":  2}\n']
        with tempfile.TemporaryDirectory() as root:
            target=Path(root)/"lines.gz";write_lines(target,lines)
            with gzip.open(target,"rb") as f:self.assertEqual(f.readlines(),lines)
