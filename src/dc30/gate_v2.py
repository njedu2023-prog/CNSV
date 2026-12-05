"""Walk-forward bias correction for conditional-v2 research, in decimal order-return units.

A known unfilled order contributes zero. An open position never contributes a
zero or a partially realized return. A score is an expected return, not a win
probability. This adjustment is shared within a date and preserves ranking.
"""
from __future__ import annotations
import argparse
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
import gzip
import json
import math
from pathlib import Path

RULE_ID = "conditional-v2-252d-positive-top10-v1"

@dataclass(frozen=True)
class Gate:
    days: int = 252
    min_known: int = 120
    min_dates: int = 40
    block_days: int = 20
    min_blocks: int = 8

def parse_date(d):
    if not isinstance(d, str) or len(d) != 8:
        raise ValueError('Expected YYYYMMDD')
    datetime.strptime(d, '%Y%m%d')
    return d

def _read(path):
    with (gzip.open if str(path).endswith('.gz') else open)(path,'rt',encoding='utf8') as f:
        for line in f:
            if line.strip():
                yield json.loads(line)

def _value(v):
    if type(v) not in (int,float) or not math.isfinite(v):
        raise ValueError("Score and realized return must be finite")
    return v

def order_outcome(r):
    """Return the date and realized order net, without imputing pending positions."""
    d=r['date']; f=r.get('fill_label'); y=r.get('net_return')
    if f not in (0,1,None):
        raise ValueError('Bad fill state')
    if f is None:
        if y is not None: raise ValueError('Profit recorded for unknown fill')
        return None
    fk=parse_date(r['fill_known_date'])
    if not d<fk: raise ValueError('Fill cannot precede signal')
    if f==0:
        if y is not None: raise ValueError('Unexpected return on non-fill')
        return fk,0.
    if y is None:
        return None
    ex=parse_date(r['exit_date'])
    if not fk<ex: raise ValueError('Exit must follow entry')
    return ex,_value(y)

def state_for_date(d, history_days, settled, cfg=Gate()):
    """history_days ends before d. settled[D] lists (date known, predicted minus actual)."""
    d=parse_date(d); window=history_days[-cfg.days:]
    if window!=sorted(set(window)) or (window and window[-1]>=d):
        raise ValueError("Calibration history must precede the scoring date")
    blocks=[]; known_days=0; last=None
    for start in range(0,len(window),cfg.block_days):
        residuals=[]
        for historic_d in window[start:start+cfg.block_days]:
            mature=[(on,e) for on,e in settled.get(historic_d,()) if on<d]
            if mature:
                known_days+=1; newest=max(on for on,_ in mature)
                last=max(last,newest) if last else newest
                residuals.extend(e for _,e in mature)
        if residuals: blocks.append((len(residuals),math.fsum(residuals)))
    n=sum(k for k,_ in blocks); m=len(blocks)
    mean=math.fsum(v for _,v in blocks)/n if n else None
    se=(math.sqrt(m/(m-1)*math.fsum((s-k*mean)**2 for k,s in blocks))/n if m>1 else None)
    ready=n>=cfg.min_known and known_days>=cfg.min_dates and m>=cfg.min_blocks and se is not None
    return dict(rule_id=RULE_ID,date=d,gate_ready=ready,prior_signal_days=len(window),
                oldest_prior_signal=(window[0] if window else None),newest_prior_signal=(window[-1] if window else None),
                latest_known_date=last,known_slots=n,known_signal_days=known_days,nonempty_blocks=m,
                mean_overprediction=mean,block_standard_error=se,
                haircut=max(0.,mean+se) if ready else None)

def apply_gate(row,state):
    if state.get('rule_id')!=RULE_ID or row['date']!=state['date']:
        raise ValueError("Calibration state does not match research rule or date")
    if state.get('latest_known_date') and state['latest_known_date']>=row['date']:
        raise ValueError("Calibration state contains information from the signal date or later")
    ready=state['gate_ready']; raw=_value(row['order_score'])
    if ready:
        reduction=_value(state['haircut'])
        if reduction<0: raise ValueError('Negative haircut')
        corrected=raw-reduction
    else:
        corrected=None
    selected=ready and row['profit_rank']<=10 and raw>0 and corrected>0
    return dict(row,gate_ready=ready,calibrated_score=corrected,eligible_trade=selected,
                gate_status=('OUTSIDE_TOP10' if row['profit_rank']>10 else 'OBSERVE_INSUFFICIENT_HISTORY' if not ready
                             else 'SHADOW_CANDIDATE' if selected else 'ABSTAIN'))

def run(rows,ledger,cfg=Gate(),next_date=None):
    by_day=defaultdict(list); ev={}; used=set()
    for r in ledger:
        key=(r['date'],r['ts_code'])
        if key in ev: raise ValueError('Duplicate ledger row')
        ev[key]=r
    for r in rows:
        key=(r['date'],r['ts_code'])
        if key in used or key not in ev: raise ValueError('Unmatched or duplicate forecast')
        used.add(key); by_day[key[0]].append(r)
    if used!=ev.keys() or not used: raise ValueError('Forecast and ledger universes differ or empty')
    days=sorted(by_day); past=[]; known={}; out=[]; states={}
    for d in days:
        group=by_day[d]
        if sorted(r['profit_rank'] for r in group)!=list(range(1,len(group)+1)):
            raise ValueError('Incomplete daily ranking')
        state=state_for_date(d,past,known,cfg); states[d]=state
        out.extend(apply_gate(r,state) for r in group)
        errs=[]
        for r in group:
            if r['profit_rank']>10 or r['order_score']<=0: continue
            result=order_outcome(ev[(d,r['ts_code'])])
            if result is not None:
                on,y=result; errs.append((on,r['order_score']-y))
        known[d]=errs; past.append(d)
    if next_date is not None:
        if parse_date(next_date)<=days[-1]: raise ValueError('next-date must follow last frozen ranking')
        states[next_date]=state_for_date(next_date,past,known,cfg)
    return out,states

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    for k in ('predictions','ledger','out'): ap.add_argument('--'+k,type=Path,required=True)
    ap.add_argument('--next-date',help='Optional date after the final ranking to freeze a state for')
    ns=ap.parse_args(); out,states=run(_read(ns.predictions),_read(ns.ledger),next_date=ns.next_date)
    ns.out.mkdir(parents=True,exist_ok=True)
    target=ns.out/'gated_predictions.jsonl.gz'; tmp=target.with_suffix('.part')
    with tmp.open('wb') as raw:
        with gzip.GzipFile(filename='',fileobj=raw,mode='wb',mtime=0) as f:
            for r in out:
                f.write((json.dumps(r,ensure_ascii=False,separators=(',',':'),allow_nan=False)+'\n').encode('utf8'))
    tmp.replace(target)
    (ns.out/'gate_states.json').write_text(json.dumps(states,ensure_ascii=False,separators=(',',':'),allow_nan=False)+'\n',encoding='utf8')
    print(f'{len(out)} candidates, {sum(r["eligible_trade"] for r in out)} shadow candidates')

if __name__=='__main__':main()
