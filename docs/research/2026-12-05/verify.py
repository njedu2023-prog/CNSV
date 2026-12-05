"""用标准库从公开派生记录核验主要历史汇总；金额均以分存储。"""
import json
from pathlib import Path
from collections import Counter
BASE = Path(__file__).resolve().parent / "evidence"
def read(name):
    data = json.loads((BASE / name).read_text(encoding="utf-8"))
    cols = data["columns"]
    assert len(set(cols)) == len(cols) and all(len(row) == len(cols) for row in data["rows"])
    return [dict(zip(cols, row)) for row in data["rows"]]
def amounts(rows, prefix):
    return [sum(r[f"{prefix}_T{h}_net_fen"] or 0 for r in rows) for h in (1, 2, 3)]
def check():
    rows = read("exit-days.json")
    assert len(rows) == 82 and len({(r["signal_date"],r["rank"]) for r in rows}) == 82
    assert all(r['policy_T1_net_fen'] == r['official_net_fen'] for r in rows)
    assert [sum(r[f"policy_T{h}_net_fen"] is not None for r in rows) for h in (1,2,3)] == [81,79,77]
    assert amounts(rows,"policy") == [16007276,5101871,8745756]
    common = [r for r in rows if all(r[f"policy_T{h}_net_fen"] is not None for h in (1,2,3))]
    assert Counter(r['rank'] for r in common) == {1:37, 2:40}
    assert amounts([r for r in common if r['rank']==1],"policy") == [9968481,3666881,4184781]
    assert amounts([r for r in common if r['rank']==2],"policy") == [7599375,2039275,4560975]
    assert amounts(common,"fixed") == [14684956,6542456,10199956]
    losses = read("loss-recovery.json")
    assert len(losses) == len({(r["sample"],r["signal_date"],r["rank"]) for r in losses}) == 282
    for k, n, expected in (("train",232,[(56,-79072419),(98,-38596795)]),("dev",41,[(20,2999899),(22,-3236482)])):
        sub = [r for r in losses if r['sample']==k]
        assert len(sub)==n
        for h,(hits,change) in zip((20,60),expected):
            assert sum(r[f'day{h}_status']=='HIT' for r in sub)==hits
            assert sum(r[f'day{h}_net_fen']-r['baseline_net_fen'] for r in sub)==change
    live = [r for r in losses if r['sample']=='forward']
    assert len(live)==9 and max(r['observed_sessions_capped_at_60'] for r in live)==43
    assert Counter(r['day20_status'] for r in live)=={'HIT':4,'DEADLINE':2,'PENDING':3}
    assert Counter(r['day60_status'] for r in live)=={'HIT':4,'PENDING':5}
    scenarios = json.loads((BASE / "capacity-and-windows.json").read_text(encoding="utf-8"))
    series = scenarios["history"]
    assert len(series) == 186 and len(scenarios["shadow"]) == 48
    for extra, expected in [(0, 89), (.0045, 74)]:
        day_net = [v - extra * cash for _, v, cash in series]
        assert sum(sum(day_net[i:i+60]) > 0 for i in range(len(day_net)-59)) == expected
    caps = {m:(one, five) for m,one,five in scenarios["capacity"]}
    assert scenarios["capacity_sample"] == 76 and caps[125][0] >= 38 and caps[207][1] >= 38
    assert caps[46][0] >= 61 and caps[95][1] >= 61 and caps[500] == (5,13)
    print("通过：82笔买入、77笔同样本对比、273笔历史触发及9笔影子触发；逐笔汇总、127个滚动窗口与容量情景通过核对。")
if __name__ == '__main__':
    check()
