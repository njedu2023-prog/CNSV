#!/usr/bin/env python3
"""Refit DC30 v2 from the same causal initialization as the continuous v1 control."""
import argparse
import gzip
import hashlib
import json
import sys
from collections import Counter
from dataclasses import asdict
from pathlib import Path
import joblib
from threadpoolctl import threadpool_limits

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
sys.path.insert(0,str(ROOT/'scripts'))
from extend_firstboard_rankings import recompute_priors,write_lines,binary_json,digest
from dc30.models import BASE_FEATURES, read_jsonl
from dc30.profit_v2 import ConfigV2,V2_CONTEXT_NAMES,run,infer_day

def key(z):return (z['date'],z['ts_code'])
def load_rows(pre,main,ctx,names,*,through=None):
    def read_events(path):
        rows=read_jsonl(path)
        return rows if through is None else [r for r in rows if r['date']<=through]
    pre_rows=read_events(pre);main_rows=read_events(main)
    if not pre_rows or not main_rows:raise ValueError('Empty prehistory or main data at requested cutoff')
    if max(z['date'] for z in pre_rows)>=min(z['date'] for z in main_rows):
        raise ValueError('Prehistory overlaps target window')
    priors=recompute_priors(pre_rows+main_rows) # In-memory only, extends the same three D priors as the v1 continuous control.
    rows=pre_rows+main_rows
    if set(names)!=BASE_FEATURES or len(names)!=16:raise ValueError('Expected the frozen original 16 features')
    if len({key(r) for r in rows})!=len(rows) or any(set(z['features'])!=BASE_FEATURES for z in rows):raise ValueError('Invalid D schema or duplicate rows')
    if ctx is None:
        return rows,priors
    cm={}
    with gzip.open(ctx,'rt',encoding='utf8') as f:
        for line in f:
            r=json.loads(line)
            if through is not None and r['date']>through:continue
            k=key(r)
            if k in cm or set(r['features'])!=set(V2_CONTEXT_NAMES):
                raise ValueError(f'Duplicate or unexpected D context fields for {k}')
            cm[k]=r['features']
    if len(rows)!=len(cm) or len({key(r) for r in rows})!=len(rows):
        raise ValueError('Context and input have a different cohort')
    if set(names)!=BASE_FEATURES or len(names)!=16:raise ValueError('Expected the frozen 16 original D features')
    for z in rows:
        if set(z['features'])!=BASE_FEATURES:raise ValueError('Base schema mismatch')
        z['features'].update(cm.pop(key(z)))
    if cm:raise ValueError('Extra context entries')
    return rows,priors

def measure(pred,lookup,field,n,positive=False):
    chosen=[(z,lookup[key(z)]) for z in pred if z[field]<=n and (not positive or z['order_score']>0)]
    tr=[(z,r) for z,r in chosen if r['net_return'] is not None]
    nonfill=sum(r['fill_label']==0 for z,r in chosen)
    gross_slots=len(tr)+nonfill
    net=sum(r['net_return'] for z,r in tr)
    failed=[r['net_return'] for z,r in tr if r['promotion_label']==0]
    hit=[r['net_return'] for z,r in tr if r['promotion_label']==1]
    ratio=lambda a,n:a/n if n else None
    return dict(candidates=len(chosen),settled_fills=len(tr),known_no_fill=nonfill,pending=len(chosen)-gross_slots,
                mean_closed=ratio(net,len(tr)),mean_known_slot=ratio(net,gross_slots),win_rate_closed=ratio(sum(r['net_return']>0 for z,r in tr),len(tr)),
                failed_settled=len(failed),failed_mean_net=ratio(sum(failed),len(failed)),failed_sum_net=sum(failed),
                failed_below_minus_9pct_count=sum(x<-.09 for x in failed),promoted_settled=len(hit),promoted_mean_net=ratio(sum(hit),len(hit)))

def compare(predictions,lookup,controls):
    result={}
    for label,pp in [('conditional_v2',predictions),*controls.items()]:
        period={}
        for yr in ['full',*sorted({z['date'][:4] for z in pp})]:
            x=pp if yr=='full' else [z for z in pp if z['date'].startswith(yr)]
            period[yr]={f'{field}_top{n}':measure(x,lookup,field,n) for field,n in [('profit_rank',10),('profit_rank',2),('promotion_rank',10)]}
            period[yr]['raw_positive_in_profit_top10']=measure(x,lookup,'profit_rank',10,positive=True)
        result[label]=period
    return result

def main():
    p=argparse.ArgumentParser(description=__doc__)
    parent=ROOT/'研究结果'; default_out=parent/'DC30条件盈利模型-20261204'
    control=parent/'DC30首板盈1至盈10-20261204'
    default_pre=control/'prehistory-input.jsonl.gz'
    for k,path in [('pre',default_pre),
                   ('main',parent/'DC30原生首板-20261204/input.jsonl.gz'),('manifest',ROOT/'research/feature_names.json'),
                   ('context',default_out/'context_features.jsonl.gz'),('v1-continuous',control/'continuous_predictions.jsonl.gz'),
                   ('v1-main',control/'predictions.jsonl.gz'),('out',default_out)]:
        p.add_argument('--'+k,type=Path,default=path)
    p.add_argument('--ablation-base-only',action='store_true',help='Fit the same five heads with only the original 16 features. Default output is the separate ablation16 folder.')
    a=p.parse_args()
    if a.ablation_base_only and a.out.resolve()==default_out.resolve():
        a.out=default_out/'ablation16'
    names=json.loads(a.manifest.read_bytes())
    rows,prior_audit=load_rows(a.pre,a.main,None if a.ablation_base_only else a.context,names)
    names=list(names)+([] if a.ablation_base_only else list(V2_CONTEXT_NAMES))
    with threadpool_limits(limits=1):
        pred,folds,bundle=run(rows,names)
    key_order=list(map(key,pred))
    lookup={key(z):z for z in rows}
    if len(pred)!=49875 or len(set(d for d,c in key_order))!=1212 or len(folds)!=21:
        raise ValueError('Incomplete five-year horizon')
    # Fixed archive keys are required to match both v1 controls exactly.
    reference_hashes={};controls={}
    for label,path in [('v1_same_training_origin',a.v1_continuous),('v1_composite_as_previously_published',a.v1_main)]:
        v1=read_jsonl(path)
        if list(map(key,v1))!=key_order:raise ValueError('Unequal v1 comparison set')
        reference_hashes[label]=digest(path);controls[label]=v1
    if a.ablation_base_only:
        name='conditional_v2_full_27'
        path=default_out/'predictions.jsonl.gz'
        controls[name]=read_jsonl(path);reference_hashes[name]=digest(path)
        if list(map(key,controls[name]))!=key_order:raise ValueError('Ablation and 27-feature control differ in cohorts')
    comparison=compare(pred,lookup,controls)
    first,last=min(d for d,c in key_order),max(d for d,c in key_order)
    last_snapshot=[{'date':z['date'],'ts_code':z['ts_code'],'name':z.get('name'),'features':z['features']}
                   for z in rows if z['date']==last]
    replay=infer_day(bundle,last_snapshot,last,expected_pool_size=len(last_snapshot))
    assert replay==sorted((p for p in pred if p['date']==last),key=lambda z:z['profit_rank'])
    a.out.mkdir(parents=True,exist_ok=True)
    write_lines(a.out/'predictions.jsonl.gz',(binary_json(z) for z in pred))
    def write(filename,values):
        (a.out/filename).write_text(json.dumps(values,ensure_ascii=False,indent=2,allow_nan=False)+'\n',encoding='utf8')
    write('folds.json',folds);write('feature_manifest.json',names);write('model_comparison.json',comparison)
    write('latest_d_features.json',last_snapshot);write('latest_raw_ranking.json',replay)
    temp=a.out/'latest_quarter.joblib.part'
    joblib.dump(bundle,temp,compress=3);temp.replace(a.out/'latest_quarter.joblib')
    if infer_day(joblib.load(a.out/'latest_quarter.joblib'),last_snapshot,last)!=replay:
        raise ValueError('Saved model did not reproduce daily ranks')
    summary=dict(format=bundle['format'],first=first,last=last,rows=len(pred),days=len({d for d,c in key_order}),
        warmup_first=min(z['date'] for z in rows),warmup_rows=len(rows)-len(pred),config=asdict(ConfigV2()),
        n_features=len(names),feature_names=names,raw_top10_summary=comparison['conditional_v2']['full']['profit_rank_top10'],promotion_top10_summary=comparison['conditional_v2']['full']['promotion_rank_top10'],
        raw_rank_1_2_summary=comparison['conditional_v2']['full']['profit_rank_top2'],
        formula='P(fill) * (P(promotion | fill) * E(net | fill, promotion) + (1 - P(promotion | fill)) * E(net | fill, no promotion))',
        selection='Raw profit/promotion rankings; no action gate in this module',
        asof='Strict training cutoff at the first signal date of the quarter; only D-close features at scoring; prior and context can use outcomes of earlier signals known by that D close.',
        tail='All settled conditional net returns kept, including losses beyond 9 percent, no second fee deduction. Both fitted branches use squared-loss estimates shrunk toward their historical conditional arithmetic means.',
        ablation_base_only=a.ablation_base_only,
        inputs={label:digest(path) for label,path in [('pre',a.pre),('main',a.main),('context',None if a.ablation_base_only else a.context),('manifest',a.manifest)] if path is not None},
        controls=reference_hashes,base_feature_prior_replay=prior_audit,
        latest_frozen_model_sha256=digest(a.out/'latest_quarter.joblib'),
        prediction_sha256=digest(a.out/'predictions.jsonl.gz'),standalone_reproduced_today=len(replay))
    write('model_summary.json',summary)
    print(json.dumps({k:summary[k] for k in ('rows','days','n_features','raw_top10_summary','promotion_top10_summary','raw_rank_1_2_summary','prediction_sha256')}))

if __name__=='__main__':main()
