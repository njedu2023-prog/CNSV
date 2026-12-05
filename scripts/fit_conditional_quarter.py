#!/usr/bin/env python3
"""Freeze a single DC30 conditional model for a new quarter.

Supply the standard historical warmup and ALL main signal days through D,
matching D-close context, and the base 16-column or full 27-column manifest.
Only the model and its cutoff audit are stored. The output directory must be
new. Source ledgers and earlier frozen models are never updated.
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory

import joblib
from threadpoolctl import threadpool_limits
from run_profit_v2 import BASE_FEATURES, V2_CONTEXT_NAMES, digest, load_rows
from dc30.models import day,quarter
from dc30.profit_v2 import FORMAT, infer_day, run

def manifest_names(manifest):
    names=json.loads(Path(manifest).read_text(encoding='utf8'))
    if not isinstance(names,list) or not all(isinstance(x,str) for x in names):
        raise ValueError('Expected an ordered JSON list of feature names')
    base=names[:16]
    if len(base)!=16 or set(base)!=BASE_FEATURES or (len(names)!=16 and names[16:]!=list(V2_CONTEXT_NAMES)):
        raise ValueError('Expected 16 base features or the full base-plus-context 27-column manifest')
    return base,base+list(V2_CONTEXT_NAMES)

def fit(*,pre,main,context,manifest,signal_date,out):
    d=day(signal_date);q=quarter(d);out=Path(out)
    if out.exists() or out.is_symlink():
        raise FileExistsError(f'Quarterly freezes require a new directory; refusing to overwrite {out}')
    base,names=manifest_names(manifest)
    rows,_=load_rows(Path(pre),Path(main),Path(context),base,through=signal_date)
    counts=Counter(r['date'] for r in rows)
    if signal_date not in counts:raise ValueError('D must be a signal day in the complete main input')
    # Detect a partial daily pool using the independent pool size (a model input).
    for r in rows:
        observed=r['features']['d_day_firstboards_log1p']
        if observed is None or not math.isclose(observed,math.log1p(counts[r['date']]),rel_tol=0,abs_tol=1e-10):
            raise ValueError(f"Incomplete candidate set on {r['date']}")
    first=min(k for k in counts if quarter(day(k))==q)
    with threadpool_limits(limits=1):
        predictions,folds,bundle=run(rows,names,target_start=signal_date,as_of=signal_date)
    if len(folds)!=1 or bundle['quarter']!=q or bundle['first_eligible_signal']!=first:
        raise ValueError('Training did not freeze on the first supplied signal day of the quarter')
    fold=folds[0]
    for key,h in fold['training'].items():
        if h['latest_label_available']>=first or h['latest_signal_date']>=first:
            raise ValueError(f'Immature label or signal entered head {key}')
    snapshot=[{k:r[k] for k in ('date','ts_code','features')} for r in rows if r['date']==signal_date]
    expected=sorted(predictions,key=lambda x:x['profit_rank'])
    out.parent.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(prefix='.conditional-freeze-',dir=out.parent) as tmp:
        tmp=Path(tmp);model=tmp/'latest_quarter.joblib';audit=tmp/'training_cutoff.json'
        joblib.dump(bundle,model,compress=3)
        if infer_day(joblib.load(model),snapshot,signal_date,len(snapshot))!=expected:
            raise ValueError('Frozen model and full D-only scoring do not reproduce the same ranking')
        record=dict(format=FORMAT,requested_D=signal_date,quarter=int(q),first_quarter_signal=first,
                    training_uses_labels_strictly_before=first,latest_training_label=bundle['latest_training_label'],
                    model_sha256=digest(model),features=names,hyperparameters=bundle['config'],training_by_head=fold['training'],
                    D_pool_size=len(snapshot),d_only_score_reproduced=True,
                    supplied_history_first=min(counts),signal_days_through_D=len(counts),rows_through_D=len(rows),
                    source_sha256={k:digest(Path(p)) for k,p in [('pre',pre),('main',main),('context',context),('manifest',manifest)]},
                    coverage='Complete historical main and prehistory are required. Counts on each supplied signal date were independently cross-checked against its D pool size; completeness of entirely absent signal dates depends on the source.',
                    cutoff_rule='The first supplied signal day of the requested calendar quarter sets the training cutoff. Only previously observed, matured labels strictly before that day are included. No D labels are needed to freeze or score.')
        audit.write_text(json.dumps(record,ensure_ascii=False,indent=2,allow_nan=False)+'\n',encoding='utf8')
        out.mkdir(exist_ok=False)
        # The directory was just exclusively created; no existing model is replaced.
        model.rename(out/model.name);audit.rename(out/audit.name)
    return record

def cli(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    for k in ('pre','main','context','manifest','out'):
        p.add_argument('--'+k,required=True,type=Path)
    p.add_argument('--date','--signal-date',dest='signal_date',required=True,help='Signal date D as YYYYMMDD')
    opts=p.parse_args(argv)
    try:result=fit(**vars(opts))
    except FileExistsError as e:p.exit(2,str(e)+'\n')
    print(json.dumps({k:result[k] for k in ('requested_D','quarter','first_quarter_signal','latest_training_label','D_pool_size','model_sha256')},ensure_ascii=False))
if __name__=='__main__':cli()
