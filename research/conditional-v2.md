# DC30 条件盈利研究版的运行与核验

该版与原默认模型共存，单独出榜。使用与历史回放一致的 D 收盘决策、T 开盘买入代理和 T+1 10:00 起可卖代理。尚不能验证的卖出收益保持未结算，开盘涨停或停牌未买记零，所有收益以买入本金计。历史分钟资料字段见 [Tushare](https://tushare.pro/document/2?doc_id=370)。

## 分数含义

- 全部合格首板按无条件晋级概率产生晋级名次。
- 盈利排序使用开盘可买概率，乘以买到后晋级与未晋级两种净收益的概率加权和。晋级概率在已经买到的条件下拟合。盈利回归保留两组原始已平仓净收益，按固定权重向对应分支的历史均值收缩。
- 每季度分别训练五个模型。训练要求每个分支用到的全部标签均早于该季度首个信号日。当天新增信息可以更新 D 收盘特征，不能重新拟合季度权重。详见[新增特征定义](conditional-features.md)和[训练审计](../reports/20261204/conditional-v2/folds.json)。
- 逐日保存原始前十、原始正分、校准后入选。校准用过去最多 252 个信号日中，原始正分前十已知的计划席位收益。已知时间严格早于 D，确认未买记零。按连续 20 个信号日计算块标准误。过去平均高估加一个标准误作为扣减，最低为零。在至少 120 个已知席位、40 个有样本日、8 个有样本块后才计算。未达到条件当天全数观察。校准分只是交易筛选分，在本次历史研究中未显示稳定盈利能力。

## 重建冻结的五年研究

在仓库根目录使用 Python 3.12 和 requirements-research.txt 固定版本。历史行情、标准输入、两版旧预测和自行生成的模型权重留在有权限的研究工作区，不随公开仓库发布。

```sh
export PYTHONPATH=src LOKY_MAX_CPU_COUNT=1
V='研究结果/DC30条件盈利模型-20261204'
L='研究结果/DC30原生首板-20261204/input.jsonl.gz'
H='研究结果/DC30首板盈1至盈10-20261204/prehistory-input.jsonl.gz'
R='reports/20261204/conditional-v2'
python -m dc30.context_v2 --input "$H" --input "$L" --calendar "$R/context-calendar.json" --out "$V"
python scripts/run_profit_v2.py
python scripts/run_profit_v2.py --ablation-base-only
python -m dc30.gate_v2 --predictions "$V/predictions.jsonl.gz" --ledger "$L" --out "$V"
python scripts/evaluate_profit_v2.py --out "$V/rebuilt-report"
python -m unittest discover -s tests -v
```

固定窗口输入的前置历史自 2020-07-01 开始。三项既有历史先验贯穿窗前及五年数据重算。完整模型为 27 项特征，16 项对照只改变特征集，并另存目录。五年研究脚本核对两份旧模型的股票、日期和覆盖后再比较。历史数据可能被供应商修订。

## 新交易日影子观察

准备经核对的沪深交易日历、当日全池标准输入以及已经更新的历史标签。日期 D 的输入应在 D 正式收盘后形成。用 `dc30.context_v2.frozen_day` 生成单日全池特征，或用上面的 context 命令对更新后的输入和日历导出 latest_features.jsonl.gz。对仍在当前训练季度的 D 可以直接使用现有冻结权重，跨季度时用通用入口生成独立目录，当季权重按该季度首个信号日前已经成熟的标签训练。仅加载自行训练且来源可信的 joblib 文件。

```sh
python scripts/fit_conditional_quarter.py --pre "$H" --main "$UPDATED_MAIN" \
  --context "$UPDATED_CONTEXT" --manifest research/feature_names.json \
  --date "$SIGNAL_DATE" --out "$NEW_QUARTER_DIRECTORY"
```

上例中的 UPDATED_MAIN 和 UPDATED_CONTEXT 应指向相同最新截面的完整历史输入与上下文。训练器拒绝覆盖既有模型目录。用本入口分别以 2026-10-08 和 2026-12-04 为观察截止日重训，得到的季度冻结权重均与历史回放逐字节相同。

当 D 还没有进入排名历史，使用 gate 命令的 `--next-date YYYYMMDD` 生成该日校准状态。输入的预测和执行记录须覆盖完全相同的历史候选，通过前一个信号日，历史标签更新到当时确实可知的状态。评分函数拒绝不符日期的校准表或不符季度的权重。股票池数量应从完整的当日首板池独立查出。完整全池无候选的交易日不应补造股票。

以下命令用 12 月 4 日归档演示独立出榜和结算。另选新的输出路径，以保留首次冻结记录的时间戳。新的 D 需要分别替换信号日、买入交易日、基准退出交易日和实际可知的结算日期。

```sh
python -m dc30.shadow_v2 freeze --model "$V/latest_quarter.joblib" \
  --input "$V/latest_features.jsonl.gz" --gate-states "$V/gate_states.json" \
  --date 20261204 --buy-date 20261207 --exit-date 20261208 --expected-count 23 \
  --out "$V/freeze-example-20261204.json"
python -m dc30.shadow_v2 settle --freeze "$R/shadow-freeze.json" \
  --ledger "$L" --as-of 20261204 --arm raw-positive --out "$V/settlement-raw-example.json"
```

可分别跟踪 `gated`、`raw-positive`、`full-top10` 和 `cash`。当日冻结文件保留全池股票、两种名次、原始分数、校准分、模型及输入指纹和保存时间。错过计划入场前窗口后再生成的记录会标记为历史回放。命令不覆盖已有冻结或结算文件，不会向券商下单。本次仅冻结了首期名单，没有设置定时调度。
