#!/usr/bin/env python3
"""Extend the frozen December 4 DC30 experiment only into its initial warmup.

Emit a five-year archive with the existing 950 scored days preserved byte for
byte, plus a separate fully continuous sensitivity fit from longer history.
Time-ordered row/feature/label validation is delegated to the native estimator.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
import sys
from collections import Counter, defaultdict, deque
from dataclasses import asdict, replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"src"))
from dc30.models import BASE_FEATURES, Config, read_jsonl, run
from threadpoolctl import threadpool_limits

TARGET_START = "20211206"
ORIGINAL_START = "20230103"
ASOF = "20261204"
ORIG_INPUT_SHA = "f97ecf1f1866f829bd564ca1b306e6b83e5975f8986d6bf83780d52e01e430bc"
ORIG_PRED_SHA = "9f1da1bf07618a9fdb79d44593c29881daeabfb5f61411a508c970a4fcab328c"
PKEYS = ("venue_promotion_20d", "stock_promotion_prior", "stock_promotion_count_log1p")


def key(row):
    return row["date"], row["ts_code"]


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1<<20), b""):
            h.update(block)
    return h.hexdigest()


def write_lines(path, lines):
    tmp = path.with_name(path.name+".part")
    with tmp.open("wb") as f:
        with gzip.GzipFile(filename="", mode="wb", fileobj=f, mtime=0, compresslevel=4) as out:
            for line in lines:
                out.write(line)
    tmp.replace(path)


def binary_json(row):
    return (json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",",":"))+"\n").encode("utf-8")


def recompute_priors(rows, compare=False):
    """Update D close using earlier cohorts whose T close was known by D.

    The venue shrinkage and stock Beta prior duplicate the native D feature
    contract. Iterate every publication date even if a market day happens to
    have no new candidates. Unobserved/suspended transitions never enter the
    denominator. Returns counts comparing supplied values to the replay.
    """
    by_day = defaultdict(list)
    releases = defaultdict(list)
    for row in rows:
        d, c = key(row)
        by_day[d].append(row)
        y, T = row["promotion_label"], row["promotion_known_date"]
        if y is None:
            continue
        if y not in (0,1) or not T or T <= d:
            raise ValueError(f"Invalid promotion outcome for {d}/{c}")
        releases[T].append((d, c, y))
    all_counts = [0,0]
    stock = defaultdict(lambda: [0,0])
    venue = defaultdict(lambda: [0,0])
    recent = deque(maxlen=20)
    changes = defaultdict(Counter)
    last_origin = ""
    checkpoints = {}
    check_days = {min(by_day), TARGET_START, "20221230", ORIGINAL_START, max(by_day)}
    for now in sorted(set(by_day)|set(releases)):
        per_origin = {}
        for d, c, hit in releases.get(now, ()):
            v = c.rsplit(".",1)[1]
            counts = per_origin.setdefault(d, defaultdict(lambda:[0,0]))
            for bucket in [all_counts, stock[c], venue[v], counts[v]]:
                bucket[0] += 1
                bucket[1] += int(hit)
        for d in sorted(per_origin):
            if d <= last_origin:
                raise ValueError("Promotion labels must refer to next-exchange-session closes")
            recent.append(per_origin[d])
            last_origin = d
        per_venue = {}
        n,h = all_counts
        g = (h+1)/(n+2)
        stage = (h+20*g)/(n+20)
        for v in ("SH","SZ"):
            vn,vh = venue[v]
            base = (vh+20*stage)/(vn+20)
            count = sum(x.get(v,(0,0))[0] for x in recent)
            hits = sum(x.get(v,(0,0))[1] for x in recent)
            per_venue[v] = (hits+10*base)/(count+10)
        if now in check_days:
            checkpoints[now] = {"known_trials":n, "known_promotions":h,
                                "last_known_origin":last_origin or None, "venue_rates":per_venue}
        for row in by_day.get(now, ()):
            d, c = key(row)
            v = c.rsplit(".",1)[1]
            sn, sh = stock[c]
            values = (per_venue[v], (sh+2)/(sn+5), math.log1p(sn))
            if d < TARGET_START:
                window = "prehistory"
            elif d < ORIGINAL_START:
                window = "early"
            else:
                window = "original_scored_period"
            for name,val in zip(PKEYS, values):
                old = row["features"][name]
                if old is None or not math.isclose(old, val, rel_tol=0, abs_tol=1e-12):
                    if compare:
                        raise ValueError(f"Native prior failed checked replay: {d}/{c}/{name}")
                    changes[window][name] += 1
                row["features"][name] = val
    return {"checkpoints":checkpoints, "changed_by_window":dict(changes)}


def verify_table(rows):
    drows = defaultdict(list)
    for r in rows:
        if r["status"] != "SCORED":
            raise ValueError(f"Warmup still overlaps requested horizon: {key(r)}")
        drows[r["date"]].append(r)
    for d, group in drows.items():
        N = len(group)
        for k in ("promotion_rank", "profit_rank", "baseline_rank"):
            if sorted(r[k] for r in group) != list(range(1,N+1)):
                raise ValueError(f"Incomplete daily ranking for {d}/{k}")
        if len({r["ts_code"] for r in group}) != N:
            raise ValueError(f"Duplicate candidates on {d}")
    return drows


def execute(pre_path, main_path, pred_path, manifest_path, out):
    if (digest(main_path), digest(pred_path)) != (ORIG_INPUT_SHA, ORIG_PRED_SHA):
        raise ValueError("The supplied original input or ranking differs from the frozen research archive")
    pre = read_jsonl(pre_path)
    main = read_jsonl(main_path)
    names = json.loads(manifest_path.read_bytes())
    if set(names) != BASE_FEATURES or len(names) != 16:
        raise ValueError("Wrong feature manifest for the frozen model")
    if not pre or max(r["date"] for r in pre) >= TARGET_START or min(r["date"] for r in main) != TARGET_START:
        raise ValueError("Overlapping or empty warmup input")
    pre_day_n = Counter(r["date"] for r in pre)
    for r in pre:
        d,c = key(r)
        if d < "20210406" and c.endswith(".SZ") and "002001" <= c[:6] <= "004999":
            raise ValueError(f"Former SME-board stock included in historical main-board cohort: {d}/{c}")
        if not math.isclose(r["features"]["d_day_firstboards_log1p"], math.log1p(pre_day_n[d]), abs_tol=1e-12, rel_tol=0):
            raise ValueError(f"D first-board pool size inconsistent with the historical main-board cohort: {d}/{c}")
    for r in pre + main:
        if set(r["features"]) != BASE_FEATURES:
            raise ValueError(f"Missing-feature field for {key(r)}; an actual null must be encoded explicitly")
    original_prior_audit = recompute_priors(main, compare=True)
    # Never mutate the on-disk frozen input. In-memory D features carry the
    # longer causal history for the extended fits only.
    extended = pre + main
    extension_prior_audit = recompute_priors(extended)
    conf = replace(Config(), eval_start="20211001")
    with threadpool_limits(limits=1):
        pred, folds, _, _ = run(extended, names, ASOF, conf)
    target = [z for z in pred if z["date"] >= TARGET_START]
    by_day = verify_table(target)
    early = [z for z in target if z["date"] < ORIGINAL_START]
    later = [z for z in target if z["date"] >= ORIGINAL_START]
    with gzip.open(pred_path,"rb") as f:
        published_bytes = f.readlines()
    published = [json.loads(z) for z in published_bytes]
    if len(target) != 49875 or len(by_day) != 1212 or not (len(early) == 11674 and len(later) == 38201):
        raise ValueError("Unexpected candidate coverage or an unscored day")
    if list(map(key,published)) != list(map(key,target)):
        raise ValueError("Requested universe differs from published archive")
    if any(z["status"]!="WARMUP" or z["profit_rank"] is not None for z in published[:len(early)]):
        raise ValueError("Expected the original pre-2023 portfolio ranking to be unavailable")
    originals = published[len(early):]
    verify_table(originals)
    tolerance_counts = Counter()
    for a,b in zip(originals,later):
        for k in ("promotion_rank","profit_rank","baseline_rank"):
            tolerance_counts[k+"_same"] += int(a[k] == b[k])
        tolerance_counts["top10_both"] += int(a["profit_rank"]<=10 and b["profit_rank"]<=10)
        tolerance_counts["top10_original"] += int(a["profit_rank"]<=10)
    out.mkdir(parents=True, exist_ok=True)
    raw_early=[binary_json(r) for r in early]
    late_bytes = published_bytes[len(early):]
    out_main = out/"predictions.jsonl.gz"
    write_lines(out/"early_predictions.jsonl.gz", raw_early)
    write_lines(out/"continuous_predictions.jsonl.gz",(binary_json(r) for r in target))
    write_lines(out_main, raw_early + late_bytes)
    with gzip.open(out_main,"rb") as f:
        main_raw = f.readlines()
    if main_raw[len(early):] != late_bytes or main_raw[:len(early)] != raw_early:
        raise ValueError("Byte equality failed for the published score rows")
    if len({x['date'] for x in early})!=262 or len({x['date'] for x in later})!=950:
        raise ValueError("Period coverage mismatch")
    source_dates={d:("extended_first_262" if d<ORIGINAL_START else "unchanged_original_950") for d in sorted(by_day)}
    def write_json(name,value):
        (out/name).write_text(json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2)+"\n",encoding="utf-8")
    write_json("session_provenance.json",source_dates)
    # The continuous history and the frozen composite have different training
    # vintages from 2023. Store the matching chronology for each ranking.
    write_json("folds.json",folds)
    original_fold_path = pred_path.with_name("folds.json")
    oldfolds = json.loads(original_fold_path.read_bytes())
    main_folds = []
    for start,end,source,archive in [(TARGET_START,early[-1]["date"],"extended_first_262",folds),
                                      (ORIGINAL_START,ASOF,"unchanged_original_950",oldfolds)]:
        for z in archive:
            first,end_z = max(z["first_signal_date"],start), min(z["last_signal_date"],end)
            if first<=end_z:
                if not z["return_fit"]:
                    raise ValueError("Unexpected untrained fold in main series")
                main_folds.append({**z,"source":source,"included_signals_from":first,
                                   "included_signals_through":end_z})
    write_json("main_folds.json",main_folds)
    prov = dict(start=TARGET_START,end=ASOF,as_of=ASOF,rows=len(target),dates=len(by_day),
        early_rows=len(early),early_days=262,early_first=early[0]["date"],early_last=early[-1]["date"],
        frozen_rows=len(later),frozen_days=950,frozen_first=later[0]["date"],frozen_last=later[-1]["date"],
        original_early_promotion_only=sum(r["p_promotion"] is not None for r in published[:len(early)]),
        original_early_profit_scored=0,uncompressed_late_lines_identical=True,
        late_bytes_sha256=hashlib.sha256(b"".join(late_bytes)).hexdigest(),
        base_config=asdict(conf),feature_names=names,
        prehistory=dict(first=min(r["date"] for r in pre),last=max(r["date"] for r in pre),days=len({r["date"] for r in pre}),
                        rows=len(pre),known_net=sum(r["net_return"] is not None for r in pre),
                        historical_mainboard_only=True,excluded_previous_SME_before="20210406",daily_pool_count_rechecked=True),
        sha256_inputs=dict(prehistory=digest(pre_path),original_input=digest(main_path),original_predictions=digest(pred_path),original_folds=digest(original_fold_path)),
        sha256_outputs={f.name:digest(f) for f in sorted(out.glob("*")) if f.name in (
            "early_predictions.jsonl.gz","continuous_predictions.jsonl.gz","predictions.jsonl.gz",
            "session_provenance.json","folds.json","main_folds.json")},
        continuous_vs_original_950=dict(tolerance_counts),original_prior_audit=original_prior_audit,
        extension_prior_audit=extension_prior_audit,
        main_record="First 262 research days reuse the extension; the final 950 keep every byte of the original ranking rows. The two portions start the historical priors and training at different dates.",
        continuous_record="Separate sensitivity fit from the beginning of the extended prehistory; all 1212 target days use one causal initialization. The four fitted heads and eligibility rules are unchanged; only earliest evaluation date and data history differ.")
    write_json("provenance.json",prov)
    return prov


if __name__ == "__main__":
    data=ROOT/"研究结果"/"DC30原生首板-20261204"
    p=argparse.ArgumentParser(description=__doc__)
    for k,path in (("pre","/tmp/dc30_rank5/pre/input.jsonl.gz"),("input",data/"input.jsonl.gz"),
                   ("frozen",data/"predictions.jsonl.gz"),("manifest",ROOT/"research/feature_names.json"),
                   ("out","/tmp/dc30_rank5/model")):
        p.add_argument("--"+k, type=Path, default=Path(path))
    a=p.parse_args()
    res=execute(a.pre,a.input,a.frozen,a.manifest,a.out)
    print(json.dumps({k:res[k] for k in ("rows","dates","early_rows","early_days","frozen_rows","frozen_days","prehistory","uncompressed_late_lines_identical")}))
