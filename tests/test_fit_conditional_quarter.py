import json
import sys
import tempfile
import unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
from fit_conditional_quarter import fit,manifest_names
from dc30.context_v2 import CONTEXT_FEATURES

class TestQuarterFreeze(unittest.TestCase):
    def test_preserve_frozen_model_and_existing_directory(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            archived=root/'latest_quarter.joblib'
            archived.write_bytes(b'existing immutable model')
            with self.assertRaises(FileExistsError):
                fit(pre='missing',main='missing',context='missing',manifest='missing',signal_date='20261204',out=root)
            self.assertEqual(archived.read_bytes(),b'existing immutable model')
    def test_base_and_full_manifests_match_order(self):
        base,full=manifest_names(ROOT/'research/feature_names.json')
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/'manifest.json'
            p.write_text(json.dumps(full))
            self.assertEqual(manifest_names(p),(base,base+list(CONTEXT_FEATURES)))
            p.write_text(json.dumps(base+['unexpected_label']))
            with self.assertRaises(ValueError):manifest_names(p)
