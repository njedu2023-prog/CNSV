"""Compare frozen DC30 conditional-profit scores on one independent execution ledger.

All returns are decimal fractions per unit of entry notional. This program never trains,
calibrates or chooses a threshold. No-fill, unresolved and no-order are different.
Run python scripts/evaluate_profit_v2.py --help for portable input/output paths.
"""
from __future__ import annotations
import argparse, bisect, csv, gzip, hashlib, json, math, random, statistics
from itertools import chain
from collections import Counter, defaultdict
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
Q=ROOT/'研究结果'
NEW=Q/'DC30条件盈利模型-20261204'
OLD=Q/'DC30首板盈1至盈10-20261204'
EVENTS=Q/'DC30原生首板-20261204'/'input.jsonl.gz'
END='20261204'
NAMES={'v2_all':'新模型强制前十','v1_all':'同起点原模型强制前十','arch_all':'已公布五年主表前十','v2_pos':'新模型原始正分','v1_pos':'同起点原模型正分','arch_pos':'已公布主表正分','v2_gate':'新模型校准后入选','cash':'全程空仓'}
BOUNDS=(-.01,-.005,0.,.005,.01)
LABELS=('<−1%','[−1%,−0.5%)','[−0.5%,0%)','[0%,0.5%)','[0.5%,1%)','≥1%')
def mean(xs):return statistics.fmean(xs) if xs else None
def ratio(a,b):return a/b if b else None
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def read(p):
    with (gzip.open(p,'rt',encoding='utf-8') if str(p).endswith('.gz') else open(p,encoding='utf-8')) as f:
        yield from (json.loads(x) for x in f if x.strip())
def keyed(rs):
    out={}
    for v in rs:
        k=(v['date'],v['ts_code'])
        if k in out:raise ValueError(f'duplicate event {k}')
        out[k]=v
    return out
def execution(e,cutoff):
    if e.get('fill_label')==0 and e.get('fill_known_date') and e['fill_known_date']<=cutoff:return 'unfilled',0.
    if e.get('fill_label')==1:
        if e.get('status')=='CLOSED' and e.get('net_known_date') and e['net_known_date']<=cutoff and e.get('net_return') is not None:return 'closed',float(e['net_return'])
        return 'pending_exit',None
    return 'pending_entry',None
def build(events,new,old,archive,gate,cutoff):
    maps=[keyed(x) for x in (events,new,old,archive,gate)]
    ks={k for k in maps[0] if '20211206'<=k[0]<=cutoff}
    for i,m in enumerate(maps[1:],1):
        if {k for k in m if '20211206'<=k[0]<=cutoff}!=ks:raise ValueError(f'universe mismatch for input {i}')
    zz=defaultdict(list)
    for k in sorted(ks):
        e,p,c,a,g=(m[k] for m in maps);state,ret=execution(e,cutoff)
        if g.get('profit_rank',p['profit_rank'])!=p['profit_rank'] or g.get('order_score',p['order_score'])!=p['order_score']:raise ValueError(f'gate changed original rank or score {k}')
        eligible,ready=g['eligible_trade'],g['gate_ready'];cs=g.get('calibrated_score')
        if type(eligible) is not bool or type(ready) is not bool:raise ValueError('boolean gate fields required')
        if eligible and not (ready and p['profit_rank']<=10 and p['order_score']>0 and cs is not None and cs>0):raise ValueError(f'gate violates policy {k}')
        promote=e.get('promotion_label') if e.get('promotion_known_date') and e['promotion_known_date']<=cutoff else None
        row=dict(d=k[0],code=k[1],name=e.get('name',''),state=state,ret=ret,promote=promote,delayed=bool((e.get('delay_sessions') or 0)>0 or e.get('delay_minutes_in_session')),cross_day=bool((e.get('delay_sessions') or 0)>0),gready=ready,eligible=eligible,calib=cs,p=p,c=c,a=a)
        for label,v in [('v2',p),('v1',c),('arch',a)]:
            if not isinstance(v.get('profit_rank'),int) or not math.isfinite(float(v['order_score'])):raise ValueError(f'unscored row {k}')
        zz[k[0]].append(row)
    for d,vs in zz.items():
        if len({r['gready'] for r in vs})!=1:raise ValueError(f'inconsistent gate readiness on {d}')
        for nm in ['p','c','a']:
            ranked=sorted(vs,key=lambda r:(-r[nm]['order_score'],r['code']))
            if any(r[nm]['profit_rank']!=i for i,r in enumerate(ranked,1)):raise ValueError(f'invalid source ranking {nm} {d}')
    return zz
def pick(vs,method):
    if method=='cash':return []
    if method=='v2_gate':return [r for r in vs if r['eligible']]
    m,policy=method.split('_')
    f={'v2':'p','v1':'c','arch':'a'}[m]
    return [r for r in vs if r[f]['profit_rank']<=10 and (policy=='all' or r[f]['order_score']>0)]
def summarize(rs):
    cnt=Counter(r['state'] for r in rs); closed=[r for r in rs if r['state']=='closed']; known=[r for r in rs if r['ret'] is not None]
    rr=[r['ret'] for r in closed];wins=[x for x in rr if x>0];loss=[x for x in rr if x<0];pr=[r['promote'] for r in rs if r['promote'] is not None]
    delays=[r['ret'] for r in closed if r['delayed']];xs=sorted(rr);worst5=xs[:math.ceil(len(xs)*.05)]
    return dict(attempted=len(rs),active_signal_days=len({r['d'] for r in rs}),closed=len(closed),known_unfilled=cnt['unfilled'],pending_entry=cnt['pending_entry'],pending_exit=cnt['pending_exit'],known_order_count=len(known),closed_win_rate=ratio(len(wins),len(closed)),mean_closed_net=mean(rr),median_closed_net=statistics.median(rr) if rr else None,observed_sum_net=sum(rr),mean_known_order_net=mean([r['ret'] for r in known]),win_mean=mean(wins),loss_mean=mean(loss),promotion_known=len(pr),promotion_rate=mean(pr),promotion_success_closed=sum(r['promote']==1 for r in closed),promotion_failure_closed=sum(r['promote']==0 for r in closed),mean_closed_net_if_promoted=mean([r['ret'] for r in closed if r['promote']==1]),mean_closed_net_if_failed_promotion=mean([r['ret'] for r in closed if r['promote']==0]),delayed_closed=len(delays),delayed_mean=mean(delays),cross_day_closed=sum(r['cross_day'] for r in closed),delayed_share_total_loss_magnitude=ratio(sum(-v for v in delays if v<0),-sum(loss)),worst_five_percent_count=len(worst5),worst_five_percent_mean=mean(worst5),worst_five_percent_share_total_loss=ratio(sum(-v for v in worst5 if v<0),-sum(loss)))
def common_views(byday,days):
    """Date-level common opportunity denominators, exact matched random expectation and idle seats."""
    data={k:[] for k in NAMES}
    for d in days:
        pool=byday[d];k=min(10,len(pool))
        if any(x['ret'] is None for x in pool):raise ValueError('common calendar contains unresolved opportunity')
        full_mean=mean([r['ret'] for r in pool]); cl=[r for r in pool if r['state']=='closed'];pp=len(cl)/len(pool)
        for nm in NAMES:
            pickd=pick(pool,nm);n=len(pickd);val=sum(r['ret'] for r in pickd);nc=sum(r['state']=='closed' for r in pickd)
            data[nm].append(dict(d=d,k=k,picks=n,s=val,closed=nc,rand=n*full_mean,rand_closed=n*pp,stock_absolute=sum(abs(r['ret']) for r in pickd)))
    return data
def common_summary(ts):
    k=sum(v['k'] for v in ts);s=sum(v['s'] for v in ts); n=sum(v['picks'] for v in ts);rc=sum(v['rand_closed'] for v in ts);va=sum(v['rand'] for v in ts)
    return dict(days=len(ts),opportunity_slots=k,selected=n,idle_slots=k-n,active_days=sum(v['picks']>0 for v in ts),no_order_days=sum(v['picks']==0 for v in ts),net_per_common_slot=ratio(s,k),net_per_attempt=ratio(s,n),mean_closed=ratio(s,sum(v['closed'] for v in ts)),matched_random_net_per_common_slot=ratio(va,k),expected_random_filled=rc,matched_random_mean_closed=ratio(va,rc),excess_net_per_common_slot=ratio(s-va,k))
def percentile(ls,q):
    z=sorted(ls); ix=(len(z)-1)*q;lo=int(ix);a=ix-lo;return z[lo]*(1-a)+z[min(lo+1,len(z)-1)]*a
def block_ci(xs,bs=20,sims=2000,seed=20261204):
    """Circular moving blocks of paired complete dates. Difference divided by common available slots."""
    n=len(xs)
    if not n:return None
    rng=random.Random(seed);arr=xs+xs;ps=[0.];pd=[0.]
    for a,b in arr:ps.append(ps[-1]+a);pd.append(pd[-1]+b)
    width=min(n,bs);samples=[]
    for _ in range(sims):
        a=b=0.;rem=n
        while rem:
            start=rng.randrange(n);length=min(width,rem);a+=ps[start+length]-ps[start];b+=pd[start+length]-pd[start];rem-=length
        samples.append(a/b)
    return dict(estimate=sum(a for a,_ in xs)/sum(b for _,b in xs),low=percentile(samples,.025),high=percentile(samples,.975),complete_days=n,block_days=width,draws=sims,seed=seed)
def paired(data,draws):
    pairs=[('v2_all','v1_all'),('v2_all','arch_all'),('v2_pos','v1_pos'),('v2_gate','v1_pos'),('v2_gate','v2_pos'),('v2_gate','cash'),('v2_gate','matched_random'),('v2_pos','matched_random'),('v2_all','matched_random'),('v2_all','cash')]
    out={}
    for a,b in pairs:
        x=data[a];y=data[b] if b!='matched_random' else None
        diffs=[(v['s']-(y[i]['s'] if y is not None else v['rand']),v['k']) for i,v in enumerate(x)]
        out[a+'_minus_'+b]=block_ci(diffs,sims=draws)
    return out
def score_audit(rs,source,tag='order_score'):
    def sv(r):return r['calib'] if tag=='calibrated_score' else r[source][tag]
    out={}
    for nm,subset in [('all_with_score',[r for r in rs if sv(r) is not None])]+[(label,[r for r in rs if sv(r) is not None and bisect.bisect_right(BOUNDS,sv(r))==i]) for i,label in enumerate(LABELS)]:
        known=[r for r in subset if r['ret'] is not None]; forecast=mean([sv(r) for r in known]); actual=mean([r['ret'] for r in known]);out[nm]=dict(n=len(known),mean_score=forecast,realized_per_known_order=actual,bias_forecast_minus_actual=None if forecast is None else forecast-actual)
    return out
def compute(byday,draws=2000):
    dates=sorted(byday);pool=[r for d in dates for r in byday[d]];complete=[d for d in dates if all(r['ret'] is not None for r in byday[d])];ready=[d for d in dates if byday[d][0]['gready']]; cr=[d for d in complete if byday[d][0]['gready']]
    out=dict(window=[dates[0],dates[-1]],signal_days=len(dates),universe=len(pool),fully_mature_calendar=dict(days=len(complete),first=complete[0] if complete else None,last=complete[-1] if complete else None,excluded=[d for d in dates if d not in set(complete)]),gate_readiness=dict(ready_days=len(ready),first=ready[0] if ready else None,last=ready[-1] if ready else None,not_ready_days=len(dates)-len(ready),ready_mature_days=len(cr)),selected={},year={},rank={},comparison={},score_bias={})
    bymethod={m:list(chain.from_iterable(pick(byday[d],m) for d in dates)) for m in NAMES}
    out['selected']={nm:summarize(ls) for nm,ls in bymethod.items()}
    for nm in NAMES:
        out['year'][nm]={y:summarize([r for r in bymethod[nm] if r['d'].startswith(y)]) for y in sorted({d[:4] for d in dates})}
    for nm,f in [('v2_all','p'),('v1_all','c'),('arch_all','a'),('v2_pos','p'),('v2_gate','p')]:
        rs=bymethod[nm];out['rank'][nm]={str(k):summarize([r for r in rs if r[f]['profit_rank']==k]) for k in range(1,11)};out['rank'][nm]['top2']=summarize([r for r in rs if r[f]['profit_rank']<=2])
    for label,days in [('all_mature_dates',complete),('gate_ready_mature_dates',cr)]:
        ddata=common_views(byday,days);out['comparison'][label]={'common':{k:common_summary(t) for k,t in ddata.items()},'paired_20day_intervals':paired(ddata,draws),'annual':{y:{k:common_summary([z for z in t if z['d'].startswith(y)]) for k,t in ddata.items()} for y in sorted({d[:4] for d in days})}}
    for tag,f in [('v2_all','p'),('v1_all','c'),('arch_all','a'),('v2_pos','p'),('v1_pos','c'),('arch_pos','a'),('v2_gate','p')]:
        rs=bymethod[tag];out['score_bias'][tag]=score_audit(rs,f)
    out['score_bias']['v2_gate_calibrated']=score_audit(bymethod['v2_gate'],'p','calibrated_score')
    branch_diagnostics={}
    for tag in ('v2_all','v2_pos','v2_gate'):
        rs=bymethod[tag]; bd={}
        for name,field,admit,target in [
            ('unconditional_promotion','p_promotion',lambda r:r['promote'] is not None,lambda r:r['promote']),
            ('buyable','p_fill',lambda r:r['state'] in ('closed','unfilled','pending_exit'),lambda r:float(r['state']!='unfilled')),
            ('promotion_among_fills','p_promotion_if_filled',lambda r:r['state'] in ('closed','pending_exit') and r['promote'] is not None,lambda r:r['promote']),
            ('net_if_promoted','expected_net_if_promoted',lambda r:r['state']=='closed' and r['promote']==1,lambda r:r['ret']),
            ('net_if_failed','expected_net_if_not_promoted',lambda r:r['state']=='closed' and r['promote']==0,lambda r:r['ret'])]:
            x=[(r['p'][field],target(r)) for r in rs if admit(r) and r['p'].get(field) is not None]
            bd[name]=dict(n=len(x),mean_forecast=mean([a for a,b in x]),mean_observed=mean([b for a,b in x]),mean_error=mean([a-b for a,b in x]),brier=mean([(a-b)**2 for a,b in x]) if name in ('unconditional_promotion','buyable','promotion_among_fills') else None)
        branch_diagnostics[tag]=bd
    out['conditional_heads_diagnostics']=branch_diagnostics
    return out
def pct(x):return '—' if x is None else f'{100*x:+.3f}%'
def pts(x):return '—' if x is None else f'{100*x:+.3f}'
def rate(x):return '—' if x is None else f'{100*x:.2f}%'
def datefmt(s):return s[:4]+'-'+s[4:6]+'-'+s[6:8] if s else '—'
def markdown(out):
    g=out['selected'];c=out['comparison']['all_mature_dates'];ready=out['comparison']['gate_ready_mature_dates'];n=g['v2_all'];v=g['v1_all'];gg=g['v2_gate'];metadata=out['fully_mature_calendar'];when=out['gate_readiness']
    L=['# DC30 条件盈利模型的五年检验','',f"从 {datefmt(out['window'][0])} 至 {datefmt(out['window'][1])}，共 {out['signal_days']:,} 个信号日、{out['universe']:,} 次主板首板机会。新模型每天强制选前十，{n['closed']:,} 笔已平仓，单笔净收益均值 **{pct(n['mean_closed_net'])}**。同一起点训练的旧模型为 **{pct(v['mean_closed_net'])}**。所有收益已扣往返 0.45%，均为历史行情模拟。",'',
       f"采用校准门槛后，{gg['active_signal_days']} 日入选、共 {gg['attempted']:,} 个席位，其中 {gg['closed']:,} 笔已平仓，均值 **{pct(gg['mean_closed_net'])}**。在所有策略共同可观察的 {metadata['days']:,} 日，每个可用席位收益为 **{pct(c['common']['v2_gate']['net_per_common_slot'])}**。空仓基线为 0。这里计入没有下单时的闲置资金。",'',(f"新前十相对同日随机的每席收益差为 {pts(c['common']['v2_all']['excess_net_per_common_slot'])} 个百分点。将原始分大于零作为入选条件，已平仓均值为 {pct(g['v2_pos']['mean_closed_net'])}。"+("**新版本的两个选择门槛均未产生正的平均扣费收益，本次证据不支持投入实盘。**" if all(z is not None and z<=0 for z in (g['v2_pos']['mean_closed_net'],gg['mean_closed_net'])) else "实盘启用仍需独立前向验证。")),'','## 三种选择规则的比较' ,'',
       '| 选择规则 | 信号数 | 已平仓 | 明确未买 | 待结或待买 | 已平仓胜率 | 已平仓平均净收益 | 每个共同席位净收益 | 匹配随机每席净收益 |','|---|---:|---:|---:|---:|---:|---:|---:|---:|']
    for m in NAMES:
        r=g[m];w=c['common'][m];L.append(f"| {NAMES[m]} | {r['attempted']:,} | {r['closed']:,} | {r['known_unfilled']:,} | {r['pending_entry']+r['pending_exit']} | {rate(r['closed_win_rate'])} | {pct(r['mean_closed_net'])} | {pct(w['net_per_common_slot'])} | {pct(w['matched_random_net_per_common_slot'])} |")
    L+=['',f"只买正分指当天原始前十中计划资金预期净收益大于零的股票，放弃的席位不递补。共同席位用各完整日期 min(10, 当日候选数) 合计作统一分母，共 {c['common']['cash']['opportunity_slots']:,} 个。未买和主动空仓的席位收益记零。尚未成熟的日期不进入该列，已平仓均值仍列出至截止日所有已结交易。随机对照在同一日、从同一全池等概率选与该策略同样多的股票，报告预期总收益除以相同分母。",'',
        '同起点旧模型使用与新模型一致的前置历史起点。已公布主表在其早段接入预热、后段沿用当时存档，单列以便与原报告衔接。五年历史已参与多轮研究，逐季向前回放具备当时可用的数据顺序，不能当作从未研究过的独立样本外业绩。','',
        '## 门槛和统计不确定性','',f"每天从过去最多 252 个信号日取原始正分前十，只使用在 D 前已知的实得席位收益。扣减额为历史平均高估加一个 20 日块标准误，下限为零。至少有 120 个已知机会、40 个有样本日、8 个有样本的 20 日块才启用。校准分大于零才入选。首次达到条件为 {datefmt(when['first'])}。五年共 {when['ready_days']} 日达到条件，{when['not_ready_days']} 日因证据不足只观察。",'',
        '| 同期配对差，每个共同席位，单位为百分点 | 全部完整日期 | 95% 区间 | 门槛已就绪的完整日期 | 95% 区间 |','|---|---:|---:|---:|---:|']
    for a,b in [('v2_all','v1_all'),('v2_pos','v1_pos'),('v2_gate','v1_pos'),('v2_gate','v2_pos'),('v2_gate','cash'),('v2_gate','matched_random'),('v2_all','matched_random')]:
        k=a+'_minus_'+b; x=c['paired_20day_intervals'][k];y=ready['paired_20day_intervals'][k]; name=NAMES[a]+' 减 '+NAMES.get(b,'同日同席位随机');fmt_ci=lambda w:'—' if w is None else pts(w['low'])+' 至 '+pts(w['high'])
        L.append(f"| {name} | {pts(x['estimate'] if x else None)} | {fmt_ci(x)} | {pts(y['estimate'] if y else None)} | {fmt_ci(y)} |")
    L+=['',f"区间采用相同日期成对、循环移动的 20 交易日块，重复 {out['bootstrap_draws']:,} 次。它衡量历史抽样误差，未覆盖已尝试多种模型的选择偏差。门槛就绪后共有 {when['ready_mature_days']} 个完整日。这段单独显示，以免把早期纯观察误作模型选出的现金。",'',
        '## 盈1至盈10分别怎样','', '| 名次 | 信号 | 已平仓 | 扣费胜率 | 均值 | 中位数 | 续板率 | 未续板且已平仓的均值 |','|---|---:|---:|---:|---:|---:|---:|---:|']
    for k in list(map(str,range(1,11)))+['top2']:
        r=out['rank']['v2_all'][k];L.append(f"| {'盈1、盈2合计' if k=='top2' else '盈'+k} | {r['attempted']:,} | {r['closed']:,} | {rate(r['closed_win_rate'])} | {pct(r['mean_closed_net'])} | {pct(r['median_closed_net'])} | {rate(r['promotion_rate'])} | {pct(r['mean_closed_net_if_failed_promotion'])} |")
    L+=['','## 每年结果','', '| 信号年 | 新前十已平仓 | 新前十均值 | 同起点旧前十均值 | 新正分已平仓／均值 | 校准后已平仓／均值 | 校准后每个共同席位 |','|---|---:|---:|---:|---:|---:|---:|']
    for y,nn in out['year']['v2_all'].items():
        vv=out['year']['v1_all'][y];p=out['year']['v2_pos'][y]; h=out['year']['v2_gate'][y]; common=c['annual'].get(y,{}).get('v2_gate',{}).get('net_per_common_slot')
        L.append(f"| {y} | {nn['closed']:,} | {pct(nn['mean_closed_net'])} | {pct(vv['mean_closed_net'])} | {p['closed']:,}／{pct(p['mean_closed_net'])} | {h['closed']:,}／{pct(h['mean_closed_net'])} | {pct(common)} |")
    L+=['','## 盈利来源和失效情形','','| 选法 | 次日可观察／续板率 | 续板已平仓均值 | 未续板已平仓均值 | 延迟退出笔数／均值 | 延迟占全部亏损金额 | 最差5%占全部亏损金额 |','|---|---:|---:|---:|---:|---:|---:|']
    for m in ['v2_all','v1_all','v2_pos','v2_gate']:
        r=g[m];L.append(f"| {NAMES[m]} | {r['promotion_known']:,}／{rate(r['promotion_rate'])} | {pct(r['mean_closed_net_if_promoted'])} | {pct(r['mean_closed_net_if_failed_promotion'])} | {r['delayed_closed']:,}／{pct(r['delayed_mean'])} | {rate(r['delayed_share_total_loss_magnitude'])} | {rate(r['worst_five_percent_share_total_loss'])} |")
    L+=['','续板率以实际可观察 T 日收盘的入选股票为分母，包含次日开盘买不到的股票。两组净收益均值各自只取已经买入并结算的一组。延迟含同日迟于目标分钟及跨日退出。金额集中度按每笔相同本金计算。此处分组用到事后行情，不能提前作为 D 日筛选条件。','',
        '## 计划资金的收益预测是否高估','', '| 样本 | 可判定席位 | 平均预测 | 每个可判定席位的实际净收益 | 预测减实际（百分点） |','|---|---:|---:|---:|---:|']
    for m,name in [('v2_all','新前十，原始分'),('v1_all','同起点旧前十，原始分'),('v2_pos','新正分，原始分'),('v1_pos','同起点旧正分，原始分'),('v2_gate','校准入选，原始分'),('v2_gate_calibrated','同批入选，校准分')]:
        r=out['score_bias'][m]['all_with_score'];L.append(f"| {name} | {r['n']:,} | {pct(r['mean_score'])} | {pct(r['realized_per_known_order'])} | {pts(r['bias_forecast_minus_actual'])} |")
    latest=out['latest'];L+=['','两个分数均使用计划资金口径。明确未成交记零，未结算排除。原始模型分解为可买概率乘成交条件下的预期净收益。校准分是用于决定是否交易的保守扣减分。两者都不等于账户收益率。','',
        '## 最新日及成交假设','',f"{datefmt(latest['date'])} 的 {latest['candidates']} 个候选已按原始盈利排序。前十中原始正分 {latest['positive_in_top10']} 个，校准后通过 {latest['selected']} 个。{'该日全数观察。' if latest['selected']==0 else '通过名单仍为研究影子候选。'} [逐股名单与两种分数](latest.csv) · [机器可读结果和来源指纹](evaluation.json)。",'',
        'D 收盘后冻结信号，下一市场交易日 T 按开盘价模拟买入，开盘即涨停或停牌放弃。买入后于 T+1 10:00 起依据可交易分钟卖出，跌停或停牌可能顺延。总往返成本为入场金额的 0.45%，已扣一次。未验证券商成交、排队、价格冲击、基金资金可持续周转。分母为席位或交易，不是基金净值，不能将均值相加当作复利年化。','']
    L+=['复算命令为 `python scripts/evaluate_profit_v2.py`。计算会先核对新、旧、校准文件与原成交账本的所有日期和股票主键，再按每日原始分重新检查排名。','']
    return '\n'.join(L)
def latest_csv(byday,path):
    d=max(byday);vs=sorted(byday[d],key=lambda v:v['p']['profit_rank'])
    keys=['signal_date','profit_rank','ts_code','name','p_promotion','p_fill','p_promotion_if_filled','expected_net_if_promoted','expected_net_if_not_promoted','expected_net_if_filled','raw_order_score','raw_top10','raw_positive_top10','gate_ready','calibrated_score','eligible_trade']
    with open(path,'w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=keys);w.writeheader()
        for v in vs:
            p=v['p'];k=p['profit_rank'];w.writerow(dict({name:p.get(name) for name in keys[4:10]},signal_date=d,profit_rank=k,ts_code=v['code'],name=v['name'],raw_order_score=p['order_score'],raw_top10=int(k<=10),raw_positive_top10=int(k<=10 and p['order_score']>0),gate_ready=int(v['gready']),calibrated_score=v['calib'],eligible_trade=int(v['eligible'])))
    return dict(date=d,candidates=len(vs),positive_in_top10=len(pick(vs,'v2_pos')),selected=len(pick(vs,'v2_gate')),gate_ready=vs[0]['gready'])
def main():
    ap=argparse.ArgumentParser(__doc__)
    for k,p in [('predictions',NEW/'predictions.jsonl.gz'),('gated',NEW/'gated_predictions.jsonl.gz'),('previous',OLD/'continuous_predictions.jsonl.gz'),('archived',OLD/'predictions.jsonl.gz'),('events',EVENTS),('out',ROOT/'reports/20261204/conditional-v2')]:ap.add_argument('--'+k,type=Path,default=p)
    ap.add_argument('--cutoff',default=END);ap.add_argument('--draws',type=int,default=2000);a=ap.parse_args()
    if a.draws<1:raise ValueError('positive bootstrap draw count required')
    byday=build(read(a.events),read(a.predictions),read(a.previous),read(a.archived),read(a.gated),a.cutoff)
    result=compute(byday,a.draws);a.out.mkdir(exist_ok=True,parents=True);result['latest']=latest_csv(byday,a.out/'latest.csv');result['bootstrap_draws']=a.draws
    result['source_sha256']={k:sha(getattr(a,k)) for k in ('events','predictions','previous','archived','gated')};result['conventions']={'return_unit':'decimal return on equal nominal capital; no reinvestment or overlap/funding constraints','known_slot':'closed net return or known no-fill zero; exclude unresolved','common_slot':'all eligible D days for which every source candidate has known return or confirmed no-fill; denominator sum(min(10,daily pool size)); unused seats count 0','paired_block_ci':'circular moving 20-date blocks with seeded resampling; two-sided 2.5% and 97.5% quantiles, historical not prospective','promotion_rate_denominator':'selected candidates with known T close independent of execution','net_of_cost':0.0045,'holdout_warning':'five-year chronological historical research, not a fresh unopened holdout or broker executions'}
    (a.out/'evaluation.json').write_text(json.dumps(result,ensure_ascii=False,allow_nan=False,indent=2)+'\n');(a.out/'evaluation.md').write_text(markdown(result),encoding='utf-8')
    print(json.dumps({'window':result['window'],'universe':result['universe'],'ready':result['gate_readiness'],'latest':result['latest'],'selected':{k:[x['attempted'],x['closed'],x['mean_closed_net']] for k,x in result['selected'].items()}},ensure_ascii=False))
if __name__=='__main__':main()
