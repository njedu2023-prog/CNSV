"""Summarize already-frozen DC30 profit ranks on the separate execution ledger.

Example: python scripts/profit_rank_performance.py --predictions merged.jsonl.gz
 --events input.jsonl.gz --start 20211206 --end 20261204 --out rank-stats.json
All rank slots count, including negative-score picks. Missing fills are not returns.
"""
from __future__ import annotations
import argparse
import collections
import gzip
import json
import math
import statistics
from pathlib import Path

def read(path):
    with (gzip.open(path, 'rt', encoding='utf8') if str(path).endswith('.gz') else open(path, encoding='utf8')) as f:
        yield from (json.loads(x) for x in f if x.strip())

def summarize(rows):
    states=collections.Counter(x['state'] for x in rows); closed=[x for x in rows if x['state']=='closed']
    rets=[x['net_return'] for x in closed]
    if rets:
        lo=min(rets); worst=[dict(signal_date=x['date'],ts_code=x['ts_code'],name=x.get('name'),exit_date=x['exit_date']) for x in closed if x['net_return']==lo]
    else: lo=None;worst=[]
    return dict(candidates=len(rows),closed=len(closed),wins=sum(r>0 for r in rets),
                win_rate=sum(r>0 for r in rets)/len(closed) if closed else None,
                average_net_return=statistics.fmean(rets) if closed else None,
                median_net_return=statistics.median(rets) if closed else None,
                worst_net_return=lo,worst_occurrences=worst,states=dict(sorted(states.items())))

def calculate(forecasts,events,start,end,k=10,positive_only=False):
    # Forecasts are linked by identity, not by row position, and must cover the whole daily pool.
    ev={}
    for x in events:
        d,c=x['date'],x['ts_code']
        if not start<=d<=end:continue
        if (d,c) in ev:raise ValueError(f'duplicate event {d} {c}')
        ev[d,c]=x
    groups=collections.defaultdict(list);seen=set();byday=collections.defaultdict(list);rankrows=[]
    for p in forecasts:
        d,c=p['date'],p['ts_code']
        if not start<=d<=end:continue
        key=d,c
        if key not in ev or key in seen:raise ValueError(f'unmatched or duplicate prediction {key}')
        seen.add(key);r=p.get('profit_rank');byday[d].append(r)
        if r is None:continue
        if not isinstance(r,int) or r<1:raise ValueError(f'invalid rank {r}')
        if r>k:continue
        if positive_only:
            score=p.get('order_score')
            if not isinstance(score,(int,float)) or not math.isfinite(score):raise ValueError('ranked candidate lacks finite order score')
            if score<=0:continue
        x=ev[key]; net=x.get('net_return'); ex=x.get('exit_date'); fill=x.get('fill_label')
        if fill is not None and (not x.get('fill_known_date') or x['fill_known_date']>end):fill=None
        if net is not None and not ex:raise ValueError('return lacks an exit date')
        if net is not None and ex<=end:
            if fill!=1 or not math.isfinite(net):raise ValueError('invalid settled trade')
            state='closed'
        elif fill==0:state='no_fill'
        elif fill==1:state='pending_exit'
        else:state='pending_entry_or_unknown'
        row=dict(date=d,ts_code=c,name=x.get('name'),profit_rank=r,state=state,exit_date=ex,
                 net_return=net if state=='closed' else None)
        groups[r].append(row);rankrows.append(row)
    if seen!=set(ev):raise ValueError(f'missing predictions for {len(set(ev)-seen)} events')
    dates=[];warm=[]
    for d,rs in sorted(byday.items()):
        if all(v is None for v in rs):warm.append(d);continue
        if any(v is None for v in rs) or sorted(rs)!=list(range(1,len(rs)+1)):raise ValueError('Incomplete daily ranking '+d)
        dates.append(d)
    if not positive_only:assert len(rankrows)==sum(min(len(byday[d]),k) for d in dates)
    return dict(positive_only=positive_only,period=[start,end],all_days=len(byday),scored_days=len(dates),scored_range=[min(dates),max(dates)] if dates else None,
                unscored_days=len(warm),short_pool_days={d:len(byday[d]) for d in dates if len(byday[d])<k},
                all=summarize(rankrows),ranks={str(i):summarize(groups[i]) for i in range(1,k+1)})

def fmt(x):return '—' if x is None else f'{x:+.2%}'.replace('-','−')
def table(s):
    lines=['| 盈利排名 | 候选记录 | 已结算成交代理 | 胜率 | 平均扣费收益 | 中位收益 | 最差单笔 |','|---|---:|---:|---:|---:|---:|---:|']
    for r,v in list(s['ranks'].items())+[('总计',s['all'])]:
        wr='—' if v['win_rate'] is None else f"{v['win_rate']:.2%}"
        lines.append(f"| {('盈'+r) if r.isdigit() else r} | {v['candidates']:,} | {v['closed']:,} | {wr} | {fmt(v['average_net_return'])} | {fmt(v['median_net_return'])} | {fmt(v['worst_net_return'])} |")
    return '\n'.join(lines)
if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--predictions',required=True,type=Path);p.add_argument('--events',required=True,type=Path);p.add_argument('--start',default='20211206');p.add_argument('--end',default='20261204');p.add_argument('--out',type=Path,required=True);p.add_argument('--positive-only',action='store_true')
    args=p.parse_args();s=calculate(read(args.predictions),read(args.events),args.start,args.end,positive_only=args.positive_only)
    args.out.parent.mkdir(parents=True,exist_ok=True); args.out.write_text(json.dumps(s,ensure_ascii=False,allow_nan=False,indent=2)+'\n',encoding='utf8')
    print(table(s))
