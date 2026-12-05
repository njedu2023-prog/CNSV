"""Score one complete signal day from a trusted, frozen DC30 quarterly model.

Input is JSONL[.gz] with date, ts_code, features and optional name. No future
prices, labels or trades are needed. Source must supply the whole D universe.
"""
from __future__ import annotations
import argparse
import gzip
import hashlib
import json
from pathlib import Path

import joblib
import numpy as np
from threadpoolctl import threadpool_limits
from .models import BASE_FEATURES, day, number, quarter, rank_pool

def p1(model,x):
    if isinstance(model,dict):
        return np.full(len(x),float(model['smoothed_constant']))
    return model.predict_proba(x)[:,1]

def infer(bundle, observations, signal_date):
    d=day(signal_date)
    if quarter(d)!=bundle['quarter']:
        raise ValueError('The model and signal date belong to different quarters. Fit the corresponding quarter first.')
    vs=sorted([v for v in observations if v['date']==signal_date],key=lambda v:v['ts_code'])
    if not vs:raise ValueError('No candidates provided for this date')
    codes=np.asarray([v['ts_code'] for v in vs])
    if len(set(codes))!=len(codes):raise ValueError('Duplicate stock in daily pool')
    cols=list(bundle['features'])
    if not cols or (set(cols)-BASE_FEATURES):raise ValueError('Unexpected frozen feature list')
    if any(not isinstance(v['features'],dict) or not (set(v['features'])<=set(cols)) for v in vs):
        raise ValueError('Unexpected D-close feature')
    # A schema error is different from a genuinely missing measurement encoded as null.
    if any(not (set(v['features'])&set(cols)) for v in vs):raise ValueError('Every candidate needs a D-close feature record')
    x=np.asarray([[number(v['features'].get(k)) for k in cols] for v in vs],dtype=float)
    with threadpool_limits(limits=1):
        pp=p1(bundle['promotion_classifier'],x); rank,pct=rank_pool(pp,codes)
        pf=p1(bundle['fill_classifier'],x)
        ret=bundle['conditional_regressor'].predict(np.column_stack([x,pp,pct]))
        score=pf*ret; final,_=rank_pool(score,codes)
    return sorted([dict(date=signal_date,ts_code=str(code),name=v.get('name'),profit_rank=int(final[i]),promotion_rank=int(rank[i]),
                        p_promotion=float(pp[i]),p_fill=float(pf[i]),expected_net_if_filled=float(ret[i]),order_score=float(score[i]),
                        candidate_top10=bool(final[i]<=bundle['config']['top_k']),model_positive=bool(score[i]>0)) for i,(code,v) in enumerate(zip(codes,vs))],key=lambda v:v['profit_rank'])

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--model',required=True,type=Path,help='Only use a trusted, self-generated joblib file.')
    p.add_argument('--input',required=True,type=Path);p.add_argument('--date',required=True)
    p.add_argument('--out',required=True,type=Path);p.add_argument('--expected-count',type=int,help='Cross-check the independently enumerated first-board pool size')
    ns=p.parse_args();opener=gzip.open if str(ns.input).endswith('.gz') else open
    with opener(ns.input,'rt',encoding='utf8') as f:
        result=infer(joblib.load(ns.model),(json.loads(line) for line in f if line.strip()),ns.date)
    if ns.expected_count is not None and len(result)!=ns.expected_count:raise ValueError('Incomplete first-board pool')
    ns.out.parent.mkdir(parents=True,exist_ok=True)
    ns.out.write_text(json.dumps(dict(signal_date=ns.date,status='RESEARCH_ONLY',pool_size=len(result),
                              model_sha256=hashlib.sha256(ns.model.read_bytes()).hexdigest(),rows=result),ensure_ascii=False,allow_nan=False,indent=2)+'\n',encoding='utf8')

if __name__=='__main__':main()
