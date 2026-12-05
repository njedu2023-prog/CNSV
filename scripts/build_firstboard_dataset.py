#!/usr/bin/env python3
"""Compile the native first-board training table using only D-close features.

Uses Python 3.9+ stdlib. All paths are overridable. With raw snapshots present:
  python3 scripts/build_firstboard_dataset.py --features-cache-out /tmp/dc30_native/d_features.jsonl.gz
After preserving that label-free cache and the event/transaction archives:
  python3 scripts/build_firstboard_dataset.py --features-cache-in /path/to/d_features.jsonl.gz
Defaults for --events and --trades point to the independently archived project ledgers.
Run --help for paths to the optional source snapshots. The cohorts are regular 10%
main-board, non-ST at D close, with a traded, non-limit-up previous session.
The complete JSONL is a research export. Only its 'features' member may enter a model.
"""
import argparse
import collections
import gzip
import hashlib
import io
import json
import math
import re
from contextlib import contextmanager
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
COHORT = {"OPEN_NORMAL", "TRADING_NO_LIMIT"}
D_TYPES = {"ONE_PRICE_UP", "OPEN_LIMIT_THEN_BELOW", "OPEN_BELOW_LIMIT"}
PROM_OBSERVED = {"LIMIT_UP", "UP", "FLAT", "DOWN", "LIMIT_DOWN"}
PROM_UNKNOWN = {"SUSPENDED", "PENDING", "DELISTED", "MISSING"}
FILL_NO = {"T_ONE_PRICE_UP", "T_OPEN_LIMIT_BROKE", "T_SUSPENDED", "T_DELISTED"}
FILL_UNKNOWN = {"T_PENDING", "T_UNKNOWN_LIMIT_OR_OPEN", "T_MISSING"}
FEATURES = {
    "d_open_gap": "D open / D official reference close - 1",
    "d_range": "(D high - D low) / D official reference close",
    "ret_5d_raw": "D unadjusted close / close five observed sessions earlier - 1; may reflect corporate actions",
    "volatility_20d": "population SD of daily raw-close returns in the last 20, excluding abs(r)>12.5%, min 10 observations",
    "volume_ratio_5d": "D volume / mean previous 5 observed volumes, min 3",
    "d_one_price_up": "1 when D OHLC are all the limit price",
    "d_day_firstboards_log1p": "natural log(1 + all qualifying first boards for D)",
    "venue_promotion_20d": "shrunk 1-to-2 rate by venue over prior 20 observed cohorts, using labels known by D close",
    "stock_promotion_prior": "shrunk stock promotion rate (known past hits + 2)/(known past trials + 5), by D close",
    "stock_promotion_count_log1p": "natural log(1 + known prior trials for this stock by D close)",
    "first_seal_minutes_from_0930": "D first seal clock minutes after 09:30, lunch included; 09:25 = -5",
    "last_seal_minutes_from_0930": "D last seal clock minutes after 09:30, lunch included; 09:25 = -5",
    "d_open_times": "number of limit-board reopenings reported at D close, 0 is meaningful",
    "turnover_fraction": "D turnover_ratio in percentage points divided by 100 (1 = 100%)",
    "seal_amount_log1p_10k_cny": "natural log(1 + D closing sealed-bid amount in yuan / 10000)",
    "traded_amount_log1p_10k_cny": "natural log(1 + D traded amount in yuan / 10000)",
}
SCHEMA = "dc30.firstboard.v1"

def op(p):
    return gzip.open(p, "rt", encoding="utf-8") if str(p).endswith(".gz") else open(p, encoding="utf-8")

def lines(p):
    with op(p) as f:
        for line in f:
            if line.strip():
                yield json.loads(line)

def digest(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()

def key(r):
    return r["date"], r["ts_code"]

def index(rows):
    result = {}
    for row in rows:
        k = key(row)
        if k in result:
            raise ValueError(f"duplicate date/code: {k}")
        result[k] = row
    return result

def exact(a, b, desc):
    if a.keys() != b.keys():
        raise ValueError(f"{desc} keys differ; missing={len(a.keys()-b.keys())}, extra={len(b.keys()-a.keys())}")

def num(x):
    if x is None or isinstance(x, bool):
        return None
    try:
        n = float(x)
        return n if math.isfinite(n) else None
    except (ValueError, TypeError):
        return None

def pos(x):
    n = num(x)
    return n if n is not None and n > 0 else None

def clock(x):
    if x is None:
        return None
    s = str(x).strip().replace(":", "")
    if not s.isdigit() or len(s) not in (5, 6):
        return None
    s = s.zfill(6)
    h, m, sec = int(s[:2]), int(s[2:4]), int(s[4:])
    if m>=60 or sec>=60 or not ("092500" <= s <= "113000" or "130000" <= s <= "150000"):
        return None
    return (h*60 + m - 570) + sec/60

def money(x):
    n = pos(x)
    return None if n is None else math.log1p(n / 10000)

def tape(r, m, p, source, liq, count):
    kind = r["d_day_type"]
    if kind not in D_TYPES:
        raise ValueError(f"unknown D close class {kind}")
    if source.get("up_limit") != source.get("close") or source["close"] != m["d_close"]:
        raise ValueError(f"event/reference close mismatch for {key(r)}")
    ref = pos(source["pre_close"])
    if ref is None:
        raise ValueError(f"invalid reference close {key(r)}")
    if liq and liq["trade_date"] != r["date"]:
        raise ValueError("liquidity date cannot differ from D")
    first, last = clock(liq.get("first_time")), clock(liq.get("last_time"))
    if first is not None and last is not None and last < first:
        raise ValueError(f"last seal predates first seal for {key(r)}")
    ot = num(liq.get("open_times"))
    to = pos(liq.get("turnover_ratio"))
    f = dict(d_open_gap=m["d_open"]/ref-1, d_range=(m["d_high"]-m["d_low"])/ref,
             ret_5d_raw=num(m.get("ret_5d")), volatility_20d=num(m.get("volatility_20d")),
             volume_ratio_5d=num(m.get("volume_ratio")), d_one_price_up=int(kind=="ONE_PRICE_UP"),
             d_day_firstboards_log1p=math.log1p(count),
             venue_promotion_20d=num(p.get("five_year_recent_20d_rate")),
             stock_promotion_prior=num(p.get("five_year_stock_prior_rate")),
             stock_promotion_count_log1p=num(p.get("five_year_stock_prior_samples_log")),
             first_seal_minutes_from_0930=first, last_seal_minutes_from_0930=last,
             d_open_times=ot if ot is not None and ot >= 0 and ot.is_integer() else None,
             turnover_fraction=to/100 if to is not None else None,
             seal_amount_log1p_10k_cny=money(liq.get("fd_amount")),
             traded_amount_log1p_10k_cny=money(liq.get("amount")))
    return f

def labels(event, t):
    d, code = key(event)
    if key(t) != (d, code) or t.get("D",d) != d:
        raise ValueError("trade/event key mismatch")
    T, U, outcome, status = t["T"], t["U"], event["outcome"], t["status"]
    if event["next_date"] != T or not d < T < U:
        raise ValueError(f"invalid exchange calendar: {d}/{T}/{U}")
    if outcome not in PROM_OBSERVED | PROM_UNKNOWN:
        raise ValueError(f"unknown promotion outcome: {outcome}")
    promotion = int(outcome=="LIMIT_UP") if outcome in PROM_OBSERVED else None
    price, net, exit_d = t.get("entry_price"), t.get("net_return"), t.get("exit_date")
    if status in FILL_NO | FILL_UNKNOWN:
        if price is not None:
            raise ValueError(f"{status} unexpected entry price")
        fill = 0 if status in FILL_NO else None
    elif status == "CLOSED" or status == "U_PENDING" or status.startswith("EXIT_"):
        if not pos(price):
            raise ValueError(f"{status} lacks valid entry")
        fill = 1
    else:
        raise ValueError(f"unknown entry status: {status}")
    if status == "CLOSED":
        if num(net) is None or not exit_d or exit_d < U:
            raise ValueError(f"closed event lacks valid exit for {(d, code)}")
        if num(t.get("gross_return")) is None or abs(t["gross_return"]-net-.0045)>1e-8:
            raise ValueError(f"round-trip charge mismatch for {(d, code)}")
    elif net is not None or exit_d is not None:
        raise ValueError(f"nonclosed event reports net or exit date for {(d, code)}")
    if status=="T_SUSPENDED" and outcome!="SUSPENDED" or status=="T_PENDING" and outcome!="PENDING":
        raise ValueError(f"outcome and status conflict for {(d, code)}")
    return dict(T=T,U=U,status=status,promotion_label=promotion,promotion_known_date=T if promotion is not None else None,
                fill_label=fill,fill_known_date=T if fill is not None else None,net_return=net,
                net_known_date=exit_d,exit_date=exit_d,entry_price=price,exit_price=t.get("exit_price"),
                entry_ST=t.get("entry_ST") if fill is not None else None,
                promotion_status=outcome,exit_time=t.get("exit_time"),filled_bar_end=t.get("filled_bar_end"),
                delay_sessions=t.get("delay_sessions"),delay_minutes_in_session=t.get("delay_minutes_in_session"))

def audit_priors(events, pri):
    """Independent replay: no current signal's target is visible until its T close."""
    matured=collections.defaultdict(list)
    by_d=collections.defaultdict(list)
    for r in events.values():
        d,c=key(r)
        by_d[d].append(c)
        if r["outcome"] in PROM_OBSERVED:
            T=r["next_date"]
            if d>=T:
                raise ValueError("prior/outcome effective date is not later than signal")
            matured[T].append((d,c,int(r["outcome"]=="LIMIT_UP")))
    history=[]; all_counts=[0,0]; stock=collections.defaultdict(lambda:[0,0])
    venue=collections.defaultdict(lambda:[0,0])
    for d in sorted(by_d):
        by_origin={}
        for origin,c,hit in matured[d]:
            v=c.rsplit(".",1)[1]
            cohort=by_origin.setdefault(origin,collections.defaultdict(lambda:[0,0]))
            for x in (all_counts,stock[c],venue[v],cohort[v]):
                x[0]+=1; x[1]+=hit
        history.extend(by_origin[i] for i in sorted(by_origin))
        for c in by_d[d]:
            v=c.rsplit(".",1)[1]; n,h=all_counts
            gn=(h+1)/(n+2); stage=(h+20*gn)/(n+20)
            vn,vh=venue[v]; base=(vh+20*stage)/(vn+20)
            count=sum(a.get(v,(0,0))[0] for a in history[-20:])
            hit=sum(a.get(v,(0,0))[1] for a in history[-20:])
            sn,sh=stock[c]
            expected={"five_year_stock_prior_rate":(sh+2)/(sn+5),
                      "five_year_stock_prior_samples_log":math.log1p(sn),
                      "five_year_recent_20d_rate":(hit+10*base)/(count+10)}
            for k,want in expected.items():
                value=num(pri[(d,c)].get(k))
                if value is None or abs(value-want)>1e-10:
                    raise ValueError(f"prior differs from as-of-D reconstruction: {d}/{c}/{k}")
    return len(events)

def verified_cache(row):
    if set(row) != {"date", "ts_code", "name", "features"} or set(row["features"]) != set(FEATURES):
        raise ValueError("cache schema differs from D-only feature allowlist")
    if any(x is not None and (isinstance(x, bool) or not isinstance(x, (float, int)) or not math.isfinite(x))
           for x in row["features"].values()):
        raise ValueError("features must be null or finite numbers")
    return row

@contextmanager
def writer(p):
    p.parent.mkdir(parents=True,exist_ok=True)
    tmp = p.with_name(p.name + ".part")
    with open(tmp,"wb") as raw:
        if str(p).endswith(".gz"):
            with gzip.GzipFile(filename="",fileobj=raw,mode="wb",mtime=0,compresslevel=5) as zipped:
                with io.TextIOWrapper(zipped, encoding="utf-8") as f:
                    yield f
        else:
            with io.TextIOWrapper(raw,encoding="utf-8") as f:
                yield f
    tmp.replace(p)

def dump(f,row):
    f.write(json.dumps(row,ensure_ascii=False,separators=(",",":"),allow_nan=False)+"\n")

def build(a):
    inputs = {}
    def src(k,p):
        inputs[k]={"file":p.name,"sha256":digest(p)}
        return p
    all_events=index(lines(src("events",a.events)))
    ev={k:r for k,r in all_events.items() if r["prev_class"] in COHORT}
    if not ev:
        raise ValueError("no qualifying first boards")
    trades=index(lines(src("trades",a.trades)))
    exact(ev,trades,"executions")
    days=collections.Counter(k[0] for k in ev)
    if a.features_cache_in:
        cache=index(verified_cache(r) for r in lines(src("D_cache",a.features_cache_in)))
        exact(ev,cache,"D cache")
    else:
        m=index(lines(src("market",a.market)))
        pri=index(lines(src("priors",a.priors)))
        exact(ev,m,"market");exact(ev,pri,"priors")
        inputs["rows_causally_validated_for_all_three_prior_features"]=audit_priors(ev,pri)
        source=index(r for r in lines(src("names_and_prices",a.names)) if key(r) in ev)
        exact(ev,source,"D readout")
        with op(src("date_specific_names",a.point_names)) as f:
            corrected=json.load(f)
        liq,files={},{}
        for p in sorted(a.liquidity_dir.glob("*.json.gz")):
            files[p.name]=digest(p)
            with op(p) as f:
                for row in json.load(f):
                    k=(row["trade_date"],row["ts_code"])
                    if k in ev:
                        if k in liq:
                            raise ValueError(f"duplicate liquidity record {k}")
                        liq[k]=row
        if not files:
            raise ValueError("missing D liquidity snapshots (use --features-cache-in for portable replay)")
        inputs["liquidity"]={"count":len(files),"sha256_by_file":files,"matched":len(liq)}
        cache={}
        for k,r in ev.items():
            d,c=k
            s=source[k]
            nm=s["name"] if s["name_source"]=="EVENT_LIST" else corrected.get(d+":"+c)
            if nm and re.match(r"^(S?\*?ST)",nm.upper().replace(" ","")):
                raise ValueError(f"historical ST at D in the eligible cohort: {d}/{c}/{nm}")
            cache[k]=verified_cache(dict(date=d,ts_code=c,name=nm or c,
                features=tape(r,m[k],pri[k],s,liq.get(k,{}),days[d])))
        inputs["names_using_code_fallback"]=sum(x["name"]==x["ts_code"] for x in cache.values())
    if a.features_cache_out:
        with writer(a.features_cache_out) as f:
            for k in sorted(ev):
                dump(f,cache[k])
    status=collections.Counter();prom=collections.Counter();fill=collections.Counter(); nulls=collections.Counter()
    name_missing=0;net_known=0
    with writer(a.output) as f:
        for k in sorted(ev):
            x=cache[k]; y=labels(ev[k],trades[k])
            dump(f,{**x,**y})
            status[y["status"]]+=1;prom[str(y["promotion_label"])]+=1;fill[str(y["fill_label"])]+=1
            nulls.update(i for i,v in x["features"].items() if v is None)
            name_missing+=x["name"]==x["ts_code"];net_known+=y["net_return"] is not None
    audit=dict(schema=SCHEMA,first=min(days),last=max(days),days=len(days),rows=len(ev),
               input_events=len(all_events),previous_class=collections.Counter(r["prev_class"] for r in all_events.values()),
               d_types=collections.Counter(r["d_day_type"] for r in ev.values()),
               status=status,promotion_label=prom,fill_label=fill,known_net=net_known,
               using_code_as_name=name_missing,inputs=inputs,features=FEATURES,
               missing_by_feature={k:nulls[k] for k in FEATURES},
               feature_as_of="D official close incl. limit tape. Prior features incorporate only earlier D cohorts with an observed label known by current D close. Inputs are retrospective snapshots; vendor revisions are not point-in-time publication archives.",
               label_policy="T open < T limit price and actual trading gives fill=1; any T limit-up open skips. Confirmed suspension gives fill=0 but unknown promotion. Unobserved market/limit/open gives null, not zero. Known promotion uses observed T close. Net is decimal only on actual observed exit_date; model proxy, not a broker fill.",
               source_contract="Prior eligibility: prior session observed nonlimit close or traded without limits. D regular main-board 10%, exclude historical ST/retirement. Multiple same-day signals retained. Amounts <=0/null unresolved, never zero-imputed; true zero reopenings retained. No T or U field enters features.",
               output_sha256=digest(a.output))
    if a.features_cache_out:
        audit["portable_cache_sha256"]=digest(a.features_cache_out)
    a.audit.parent.mkdir(parents=True,exist_ok=True)
    a.audit.write_text(json.dumps(audit,indent=2,ensure_ascii=False)+"\n",encoding="utf-8")
    return audit

def args(argv=None):
    p=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    d=PROJECT/"研究结果/DC30首板-20261204"
    for k,path in [("events",d/"首板标签.jsonl.gz"),("trades",d/"模拟交易.jsonl.gz"),
           ("market","/tmp/dc30ridge/market/hgb_market.jsonl.gz"),("priors","/tmp/dc30ridge/upstream/stage1_priors.jsonl.gz"),
           ("names","/tmp/a5limit/events.jsonl"),("point-names","/tmp/a5limit/point_in_time_names.json"),
           ("liquidity-dir","/tmp/dc30ridge/liquidity"),("output","/tmp/dc30_native/input.jsonl.gz"),
           ("audit","/tmp/dc30_native/input-audit.json"),("features-cache-in",None),("features-cache-out",None)]:
        p.add_argument("--"+k,default=Path(path) if path else None,type=Path)
    return p.parse_args(argv)

if __name__=="__main__":
    res=build(args())
    print(json.dumps({k:res[k] for k in ("rows","days","known_net","status","output_sha256")},ensure_ascii=False))
