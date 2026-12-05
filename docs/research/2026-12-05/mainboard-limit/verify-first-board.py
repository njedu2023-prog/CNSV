"""Cross-check equal-trade and equal-signal-date baselines against full proxy exits.
The T closing label is used only for retrospective attribution.
"""
import argparse,collections,gzip,hashlib,json,math,statistics as s
from pathlib import Path
def labels_and_stats(flags,trades):
    flags={(r['date'],r['ts_code']):r for line in gzip.open(flags,'rt') if (r:=json.loads(line))['prev_class'] in ['OPEN_NORMAL','TRADING_NO_LIMIT']}
    tx=[json.loads(line) for line in gzip.open(trades,"rt")]
    assert len(flags)==len(tx)==len({(r['date'],r['ts_code']) for r in tx})
    assert all((r['date'],r['ts_code']) in flags for r in tx)
    st=collections.Counter(r['status'] for r in tx)
    assert all(abs(r['gross_return']-r['net_return']-0.0045)<1.01e-12 for r in tx if r['status']=='CLOSED')
    def met(t):
        v=[r['net_return'] for r in t];return dict(n=len(v),net_mean=s.mean(v) if v else None,positive=sum(x>0 for x in v),median=s.median(v) if v else None)
    def segment(rows):
        en=[r for r in rows if r['status']=='CLOSED']
        wins=[r for r in en if flags[r['date'],r['ts_code']]['outcome']=='LIMIT_UP']
        other=[r for r in en if flags[r['date'],r['ts_code']]['outcome']!='LIMIT_UP']
        a,b=met(wins),met(other)
        day=collections.defaultdict(list)
        for r in rows:day[r['date']].append(r)
        censored=collections.Counter()
        expected=[]
        for d,ls in day.items():
            if any((r['entry_price'] is not None and r['status']!='CLOSED') or r['status']=='T_PENDING' for r in ls):censored['days_with_unfinished_outcome']+=1;continue
            # Uniformly sampled D signals with unfilled order contributing 0 to planned capital.
            gains=[r['net_return'] if r['status']=='CLOSED' else 0 for r in ls];expected.append(s.mean(gains))
        return dict(all_closed=met(en),T_second_board=a,T_no_second_board=b,
                    historical_break_even_mix_fraction=-b['net_mean']/(a['net_mean']-b['net_mean']) if a['net_mean']>0>b['net_mean'] else None,
                    equal_day_planned_slot_mean=s.mean(expected),complete_signal_days=len(expected),excluded_days=dict(censored))
    return dict(status=st,all=segment(tx),years={y:segment([r for r in tx if r['date'].startswith(y)]) for y in sorted({r['date'][:4] for r in tx})})
if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument("flags"); p.add_argument("trades"); a=p.parse_args()
    report=json.loads((Path(__file__).parent/"first-board-summary.json").read_text())
    for path in (a.flags,a.trades):
        path=Path(path); assert hashlib.sha256(path.read_bytes()).hexdigest()==report["local_gzip_sha256"][path.name]
    result=labels_and_stats(a.flags,a.trades)
    assert result["all"]==report["posthoc_outcome_groups"]
    assert result["status"]==report["all_execution"]["counts"]
    for yr,row in result["years"].items():
        closed=row["all_closed"]; expected=report["per_year"][yr]
        assert closed["n"]==expected["sold"] and abs(closed["net_mean"]-expected["net_mean"])<1e-12
    print("Verified signal coverage, closed-trade outcomes, paired groups and year-by-year net means.")
