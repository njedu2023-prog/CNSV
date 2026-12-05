"""Quarterly conditional net-return model for the complete daily first-board pool.

Each head is trained only on formerly observed rows after all labels required by
that head have matured. A zero return for a failed entry is implicit in the
unconditional order expectation. The two regression targets already include
the modeled round trip cost and are never clipped, dropped by severity, taxed
again, or combined using realized future promotion outcomes at inference.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor
from threadpoolctl import threadpool_limits

from .models import BASE_FEATURES, day, mature, number, quarter, rank_pool, snapshot_mask

from .context_v2 import CONTEXT_FEATURES as V2_CONTEXT_NAMES

V2_FEATURES = BASE_FEATURES | frozenset(V2_CONTEXT_NAMES)
FORMAT = 'DC30.conditional-profit.v2'
HEADS = ('promotion','fill','promotion_if_filled','return_if_promoted','return_if_not_promoted')

@dataclass(frozen=True)
class ConfigV2:
    classifier_iterations:int=80
    classifier_leaves:int=9
    classifier_min_leaf:int=55
    classifier_learning_rate:float=.045
    classifier_l2:float=14.
    regressor_iterations:int=80
    regressor_leaves:int=7
    regressor_min_leaf:int=100
    regressor_learning_rate:float=.04
    regressor_l2:float=25.
    branch_mean_prior_rows:int=600
    min_head_dates:int=30
    min_classifier_rows:int=240
    min_return_rows:int=100
    random_state:int=30

def validate_names(names):
    if not names or len(names)!=len(set(names)) or not set(names)<=V2_FEATURES:
        raise ValueError('Unexpected D-only feature manifest for v2')

def make_x(rows,names):
    validate_names(names)
    name_set=set(names)
    arr=[]
    for r in rows:
        if not isinstance(r.get('features'),dict) or set(r['features'])!=name_set:
            raise ValueError('Every supplied candidate must match the D-close schema, with unavailable measurements encoded as null')
        arr.append([number(r['features'][k]) for k in names])
    return np.asarray(arr,dtype=float)

def prepare(rows,names,as_of):
    end=day(as_of)
    rows=sorted((r for r in rows if day(r['date'])<=end),key=lambda r:(r['date'],r['ts_code']))
    if not rows:raise ValueError('No candidates')
    d=np.array([day(r['date']) for r in rows],dtype=int)
    c=np.array([r['ts_code'] for r in rows])
    if any(not isinstance(r['ts_code'],str) or not r['ts_code'] for r in rows) or len(set(zip(d,c)))!=len(d):
        raise ValueError('Invalid or duplicate date/security')
    a=dict(d=d,c=c,x=make_x(rows,names))
    for short,lk,tk in [('p','promotion_label','promotion_known_date'),('f','fill_label','fill_known_date'),('r','net_return','exit_date')]:
        y=np.array([number(r.get(lk)) for r in rows],dtype=float)
        t=np.array([day(r[tk]) if r.get(tk) else 0 for r in rows],dtype=int)
        if (np.isfinite(y)&(t<=d)).any():raise ValueError('Label at or before signal date: '+lk)
        if short!='r' and (np.isfinite(y)&~np.isin(y,[0,1])).any():raise ValueError('Invalid binary target')
        y[t>end]=np.nan
        a[short]=y;a[short+'k']=t
    valid=np.isfinite(a['r'])
    if (valid&((a['f']!=1)|(a['rk']<=a['fk']))).any():
        raise ValueError('Realized net regression labels require prior observed fills')
    return a

def fit_head(x,y,kind,cfg):
    n=len(y)
    if not n:raise ValueError('Cannot train a head without labels')
    mean=float(y.mean())
    if kind=='class':
        if len(np.unique(y))==1:return dict(kind='constant',value=(y.sum()+1)/(n+2),n=n)
        clf=HistGradientBoostingClassifier(early_stopping=False,random_state=cfg.random_state,
            max_iter=cfg.classifier_iterations,learning_rate=cfg.classifier_learning_rate,max_leaf_nodes=cfg.classifier_leaves,
            min_samples_leaf=cfg.classifier_min_leaf,l2_regularization=cfg.classifier_l2)
        return dict(kind='classifier',model=clf.fit(x,y.astype(int)),n=n)
    # Learn the arithmetic conditional mean, including the realized tails.
    # Fixed shrinkage reduces variance in the smaller promotion branch.
    if np.ptp(y)==0:return dict(kind='constant',value=mean,n=n)
    reg=HistGradientBoostingRegressor(loss='squared_error',early_stopping=False,random_state=cfg.random_state,
        max_iter=cfg.regressor_iterations,learning_rate=cfg.regressor_learning_rate,max_leaf_nodes=cfg.regressor_leaves,
        min_samples_leaf=cfg.regressor_min_leaf,l2_regularization=cfg.regressor_l2)
    return dict(kind='regressor',model=reg.fit(x,y),n=n,raw_net_training_mean=mean,
                model_weight=n/(n+cfg.branch_mean_prior_rows))

def head_prediction(head,x):
    if head['kind']=='constant':return np.full(len(x),head['value'],dtype=float)
    if head['kind']=='classifier':return head['model'].predict_proba(x)[:,1]
    if head['kind']=='regressor':
        w=head['model_weight']
        return w*head['model'].predict(x)+(1-w)*head['raw_net_training_mean']
    raise ValueError('Unrecognized head type')

def score_matrix(bundle,x,codes,dates):
    out={}
    hs=bundle['heads']
    for k,key in zip(HEADS,('p_promotion','p_fill','p_promotion_if_filled','expected_net_if_promoted','expected_net_if_not_promoted')):
        out[key]=head_prediction(hs[k],x)
    if not all(np.isfinite(v).all() for v in out.values()):
        raise ValueError('Nonfinite prediction')
    q=out['p_promotion_if_filled']
    out['expected_net_if_filled']=q*out['expected_net_if_promoted'] + (1-q)*out['expected_net_if_not_promoted']
    out['order_score']=out['p_fill']*out['expected_net_if_filled']
    sz=len(x)
    rp,rn=np.empty(sz,dtype=int),np.empty(sz,dtype=int)
    for d in np.unique(dates):
        i=np.flatnonzero(dates==d)
        rp[i]=rank_pool(out['order_score'][i],codes[i])[0]
        rn[i]=rank_pool(out['p_promotion'][i],codes[i])[0]
    out.update(profit_rank=rp,promotion_rank=rn)
    res=[]
    for i in range(sz):
        z=dict(date=str(dates[i]),ts_code=str(codes[i]),fold=int(bundle['quarter']),status='SCORED',
               n_missing_d_features=int(np.isnan(x[i]).sum()))
        for k,v in out.items():z[k]=int(v[i]) if k.endswith('_rank') else float(v[i])
        z['candidate_top10']=z['profit_rank']<=10
        res.append(z)
    return res

def infer_day(bundle, observations, signal_date, expected_pool_size=None):
    """Accept a full, dated D-only feature snapshot. Return rows by profit rank."""
    d=day(signal_date)
    if bundle.get('format')!=FORMAT or quarter(d)!=bundle['quarter'] or day(bundle['first_eligible_signal'])>d:
        raise ValueError('Wrong archive or outside the frozen quarter')
    rows=sorted((z for z in observations if z['date']==signal_date),key=lambda z:z['ts_code'])
    codes=np.asarray([r['ts_code'] for r in rows])
    if not rows or len(set(codes))!=len(rows):
        raise ValueError('Empty or duplicate daily cohort')
    if expected_pool_size is not None and len(codes)!=expected_pool_size:
        raise ValueError('Incomplete daily cohort')
    x=make_x(rows,bundle['features'])
    with threadpool_limits(limits=1):
        return sorted(score_matrix(bundle,x,codes,np.full(len(rows),d)),key=lambda r:r['profit_rank'])

def training_masks(a,start):
    d=a['d'];p=mature(d,a['pk'],a['p'],start);f=mature(d,a['fk'],a['f'],start)
    filled=f&(a['f']==1);both=p&filled
    ret=both&mature(d,a['rk'],a['r'],start)
    return (p,f,both,ret&(a['p']==1),ret&(a['p']==0))

def run(rows,names,*,as_of='20261204',target_start='20211206',cfg=ConfigV2()):
    a=prepare(rows,names,as_of)
    first=day(target_start);d,c,x=a['d'],a['c'],a['x'];q=quarter(d)
    all_predictions=[];folds=[];last=None
    for z in sorted(np.unique(q[d>=first])):
        period=np.flatnonzero(q==z)
        predict=period[d[period]>=first]
        start=int(d[period[0]]) # first observed pool day of WHOLE quarter, independent of evaluation horizon
        masks=training_masks(a,start)
        ys=(a['p'],a['f'],a['p'],a['r'],a['r'])
        kt=(a['pk'],a['fk'],np.maximum(a['pk'],a['fk']),np.maximum.reduce([a['pk'],a['fk'],a['rk']]),np.maximum.reduce([a['pk'],a['fk'],a['rk']]))
        heads={};details={}
        for i,(name,mask,y,kt_i) in enumerate(zip(HEADS,masks,ys,kt)):
            n=int(mask.sum()); nd=len(np.unique(d[mask]))
            if nd<cfg.min_head_dates or n<(cfg.min_classifier_rows if i<3 else cfg.min_return_rows):
                raise ValueError(f'Insufficient historical labels for quarter {z} head {name}: {n}/{nd}')
            details[name]=snapshot_mask(mask,d,kt_i)
            details[name]['raw_training_mean']=float(y[mask].mean())
            if i>=3:
                details[name].update(raw_training_min=float(y[mask].min()),raw_training_max=float(y[mask].max()),
                    net_losses_over_9pct=int((y[mask]<-.09).sum()),clipped_count=0,
                    model_weight=float(n/(n+cfg.branch_mean_prior_rows)))
            heads[name]=fit_head(x[mask],y[mask],'class' if i<3 else 'return',cfg)
        if (masks[3]&masks[4]).any():raise ValueError('Conditional branches overlap')
        bundle=dict(format=FORMAT,quarter=int(z),first_eligible_signal=str(start),features=list(names),
                    config=asdict(cfg),heads=heads,latest_training_label=max(v['latest_label_available'] for v in details.values()))
        all_predictions.extend(score_matrix(bundle,x[predict],c[predict],d[predict]))
        folds.append(dict(quarter=int(z),training_cut_before=str(start),included_start=str(d[predict].min()),
                          included_end=str(d[predict].max()),test_rows=len(predict),training=details))
        last=bundle
    return all_predictions,folds,last
