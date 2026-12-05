"""As-of-D-close context for regular first boards. Requires the entire eligible D cohort.
See research/conditional-features.md for definitions and time availability. Research data, no order routing.
"""
import argparse
import gzip
import hashlib
import json
import math
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict, deque
from pathlib import Path

CONTEXT_FEATURES = (
    "ctx_d_one_price_rate", "ctx_d_reopen_rate", "ctx_d_late_seal_rate",
    "ctx_rel_last_seal_early", "ctx_rel_seal_to_amount", "ctx_5d_promotion_rate",
    "ctx_5d_closed_net_mean", "ctx_5d_failed_net_mean", "ctx_5d_failed_loss9_rate",
    "ctx_5d_exit_delay_rate", "ctx_20d_sealbin_failed_net_mean",
)
DOMAIN = ("d_one_price_up", "d_open_times", "last_seal_minutes_from_0930",
          "seal_amount_log1p_10k_cny", "traded_amount_log1p_10k_cny")
OLD_PRIORS = ("venue_promotion_20d", "stock_promotion_prior", "stock_promotion_count_log1p")
MIN_RECENT, MIN_BUCKET = 10, 20

def val(x):
    if x is None or not isinstance(x,(int,float)) or not math.isfinite(x):
        return None
    return float(x)

def avg(xs, minimum=1):
    v=[x for x in xs if x is not None]
    return sum(v)/len(v) if len(v)>=minimum else None

def ranks(xs):
    observed=sorted(x for x in xs if x is not None)
    n=len(observed)
    return [None if x is None else .5 if n<=1 else
            (bisect_left(observed,x)+bisect_right(observed,x)-1)/(2*(n-1))
            for x in xs]

def bucket(last):
    if last is None:return None
    return 0 if last<=30 else 2 if last>=300 else 1

def local_tape(rows):
    """All members of the D pool, including nontradable-on-T names. No label access."""
    inp=[r["features"] for r in rows]
    for v in inp:
        if "d_day_firstboards_log1p" in v:
            size=val(v["d_day_firstboards_log1p"])
            if size is None or abs(size-math.log1p(len(rows)))>1e-10:
                raise ValueError("incomplete D cohort or mismatched as-of pool size")
        if not all(k in v for k in DOMAIN):
            raise ValueError("incomplete D feature keys; use null for unavailable observations")
    last=[val(q["last_seal_minutes_from_0930"]) for q in inp]
    ot=[val(q["d_open_times"]) for q in inp];one=[val(q["d_one_price_up"]) for q in inp]
    rat=[]
    for q in inp:
        sell,buy=(val(q[k]) for k in DOMAIN[-2:])
        # Stored as log(1 + CNY/10,000). Undo separately, then compare within the same day.
        rat.append(math.expm1(sell)/math.expm1(buy) if sell is not None and buy is not None and sell>=0 and buy>0 else None)
    rates=(avg(one),avg([None if x is None else int(x>0) for x in ot]),
           avg([None if x is None else int(x>=300) for x in last]))
    rel_early=ranks([None if x is None else -x for x in last]);rel_seal=ranks(rat)
    for i,r in enumerate(rows):
        yield r, dict(zip(CONTEXT_FEATURES[:5],(*rates,rel_early[i],rel_seal[i]))), bucket(last[i])

def iterate(rows, calendar=None):
    """Emit (D record, eleven extras, three continuous base priors).

    Uses only labels from strictly earlier signals and on/after their actual availability.
    Passing exchange calendar makes no-signal sessions count as sessions. For the supplied
    full archive there is at least one event on every exchange date.
    """
    by=defaultdict(list); maturity=defaultdict(list); seen=set()
    for r in rows:
        d,c=r["date"],r["ts_code"];k=(d,c)
        if k in seen:raise ValueError(f"duplicate event {k}")
        seen.add(k);by[d].append(r)
        y=r.get("promotion_label"); ty=r.get("promotion_known_date")
        if (y is None)!=(ty is None) or (y is not None and (y not in (0,1) or ty<=d)):
            raise ValueError(f"invalid promotion label/date {k}")
        if y is not None:
            maturity[ty].append(("p",d,c,y))
        net=val(r.get("net_return")); ex=r.get("exit_date")
        if (net is None)!=(ex is None) or (ex and ex<=d):
            raise ValueError(f"invalid realized net/exit date {k}")
        if ex:
            if r.get("net_known_date",ex)!=ex or (r.get("U") and ex<r["U"]):
                raise ValueError(f"invalid net-known date {k}")
            sess=r.get("delay_sessions");mins=r.get("delay_minutes_in_session")
            delay=None if sess is None or mins is None else int(sess>0 or bool(mins))
            maturity[ex].append(("r",d,c,(net,delay)))
            if y==0:
                known=max(ex,ty)
                b=bucket(val(r["features"]["last_seal_minutes_from_0930"]))
                maturity[known].append(("f",d,c,(net,b)))
    days=list(calendar) if calendar is not None else sorted(by)
    if not days or sorted(set(days))!=days or set(by)-set(days):
        raise ValueError("provide a unique increasing exchange calendar covering D")
    day_set=set(days)
    if any(days[0]<=d<=days[-1] and d not in day_set for d in maturity):
        raise ValueError("in-range label date absent from exchange calendar")
    w=deque(maxlen=20);hist_by_venue=deque(maxlen=20)
    alln=[0,0];stock=defaultdict(lambda:[0,0]);venue=defaultdict(lambda:[0,0])
    for d in days:
        mature=maturity.get(d,());today={"p":[],"r":[],"f":[]}
        origin=defaultdict(lambda:defaultdict(lambda:[0,0]))
        for kind,dd,c,z in mature:
            assert dd<d
            today[kind].append(z)
            if kind=="p":
                v=c.rsplit(".",1)[1]
                for a in (alln,stock[c],venue[v],origin[dd][v]):
                    a[0]+=1;a[1]+=z
        for dd in sorted(origin):hist_by_venue.append(origin[dd])
        w.append(today)
        if d not in by:continue
        rw=list(w)[-5:]
        rp=[p for e in rw for p in e["p"]];rc=[p for e in rw for p in e["r"]];rf=[p for e in rw for p in e["f"]]
        sums=(avg(rp,MIN_RECENT),avg([x for x,_ in rc],MIN_RECENT),avg([x for x,_ in rf],MIN_RECENT),
              avg([int(x<=-.09) for x,_ in rf],MIN_RECENT),avg([v for _,v in rc],MIN_RECENT))
        bk={b:avg([net for e in w for net,v in e["f"] if v==b],MIN_BUCKET) for b in range(3)}
        for r,tape,b in local_tape(sorted(by[d],key=lambda x:x["ts_code"])):
            # These three existing variables previously cold-started at the window boundary;
            # use one continuous history for an externally frozen 27-feature snapshot.
            c=r["ts_code"];v=c.rsplit(".",1)[1];n,h=alln
            overall=(h+1)/(n+2);stage=(h+20*overall)/(n+20)
            nv,hv=venue[v];vp=(hv+20*stage)/(nv+20)
            count=sum(a.get(v,(0,0))[0] for a in hist_by_venue)
            hit=sum(a.get(v,(0,0))[1] for a in hist_by_venue)
            ns,hs=stock[c]
            old=dict(zip(OLD_PRIORS,((hit+10*vp)/(count+10),(hs+2)/(ns+5),math.log1p(ns))))
            yield r, {**tape,**dict(zip(CONTEXT_FEATURES[5:],(*sums,bk.get(b))))}, old

def build_context_rows(rows,calendar=None):
    for r,f,_ in iterate(rows,calendar):
        yield {"date":r["date"],"ts_code":r["ts_code"],"features":f}

def frozen_day(day,day_rows,history_rows,calendar):
    """Score-time input: D-only rows for full D pool, and historical rows with known dates."""
    today=[]
    for r in day_rows:
        if r['date']!=day:raise ValueError('day_rows must all be as-of D')
        today.append({k:r[k] for k in ('date','ts_code','name','features') if k in r})
    rows=[r for r in history_rows if r['date']<day]+today
    for r,f,old in iterate(rows,[d for d in calendar if d<=day]):
        if r['date']==day:
            yield {**{k:r[k] for k in ('date','ts_code','name') if k in r},"features":{**r['features'],**old,**f}}

def read_jsonl(path):
    with (gzip.open(path,"rt",encoding="utf8") if str(path).endswith(".gz") else open(path,encoding="utf8")) as f:
        return [json.loads(s) for s in f if s.strip()]

def write_json(p,obj):
    p.write_text(json.dumps(obj,ensure_ascii=False,indent=2)+"\n",encoding="utf8")

def export(inputs,out,calendar):
    rows=[r for p in inputs for r in read_jsonl(p)];counts=Counter();missing=defaultdict(Counter)
    low=min(r["date"] for r in rows);high=max(r["date"] for r in rows)
    dates={r['date'] for r in rows}
    calc=[d for d in calendar if low<=d<=high]
    out.mkdir(exist_ok=True,parents=True);dest=out/"context_features.jsonl.gz"; latest=[]
    with open(dest.with_suffix(".part"),"wb") as raw:
        with gzip.GzipFile(filename="",mode="wb",fileobj=raw,mtime=0,compresslevel=6) as gz:
            for r,f,old in iterate(rows,calc):
                d=r["date"];c=r['ts_code'];seg='warm' if d<'20211206' else 'evaluation'
                counts[seg]+=1;missing[seg].update(k for k,x in f.items() if x is None)
                line=dict(date=d,ts_code=c,features=f)
                gz.write((json.dumps(line,separators=(",",":"),allow_nan=False)+"\n").encode())
                if d==high:
                    latest.append(dict(date=d,ts_code=c,name=r.get('name'),features={**r["features"],**old,**f}))
    dest.with_suffix(".part").replace(dest)
    target=out/('d_close_features_'+high+'.jsonl')
    with open(target,'w',encoding='utf8') as f:
        for v in latest:f.write(json.dumps(v,ensure_ascii=False,separators=(',',':'),allow_nan=False)+'\n')
    frozen=out/'latest_features.jsonl.gz'
    with frozen.with_suffix('.part').open('wb') as raw:
        with gzip.GzipFile(filename='',mode='wb',fileobj=raw,mtime=0,compresslevel=6) as gz:
            gz.write(target.read_bytes())
    frozen.with_suffix('.part').replace(frozen)
    write_json(out/'context-calendar.json',calc)
    audit=dict(latest_gzip_sha256=hashlib.sha256(frozen.read_bytes()).hexdigest(),first=low,last=high,signal_days=len(dates),calendar_days=len(calc),no_signal_dates=sorted(set(calc)-dates),
               by_segment=dict(counts),missing_by_feature={s:{k:c[k] for k in CONTEXT_FEATURES} for s,c in missing.items()},
               context_features=CONTEXT_FEATURES,promotion_and_net_window='label arrival dates including D, signals strictly earlier than D',
               latest_rows=len(latest),latest_feature_count=len(latest[0]['features']),
               inputs={Path(p).name+':'+Path(p).parent.name:hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in inputs},
               context_sha256=hashlib.sha256(dest.read_bytes()).hexdigest(),frozen_sha256=hashlib.sha256(target.read_bytes()).hexdigest())
    write_json(out/'context-audit.json',audit);print(json.dumps(audit,ensure_ascii=False))
    return audit

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--input',action='append',required=True);p.add_argument('--calendar',action='append',required=True)
    p.add_argument('--out',type=Path,required=True);a=p.parse_args()
    calendar=sorted({d for f in a.calendar for d in json.loads(Path(f).read_text())})
    export(a.input,a.out,calendar)

if __name__=='__main__':main()
