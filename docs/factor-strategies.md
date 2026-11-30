# 52 周高点强度与跳月截面动量

这两条策略直接在当日符合行情覆盖要求的股票间排序。前者寻找接近年内最高价的股票，后者寻找在最近一个月之前涨幅领先的股票。同一只股票可以满足其中一项，也可以同时入选两项。

同一复验命令另行输出“低位首次突破”。它先要求价格处于年内低位，再检查当日收盘是否首次越过此前 20 日的最高成交价。[低位策略的依据与对照结果](opensource-design.md)

## 排名如何计算

| 策略 | 排名依据 | 价格窗口 |
| --- | --- | --- |
| 52 周高点强度 `high52` | 信号日收盘 ÷ 过去 252 个市场交易日的最高成交价，按比值降序 | 分母使用有效成交日的后复权日线最高价，含信号日。当日盘中创新高、收盘回落时，比值小于 1 |
| 跳月截面动量 `momentum_12_1` | T−21 日收盘 ÷ T−252 日收盘 − 1，按收益率降序 | 从约十二个月前算至一个月前，实际衡量 231 个交易日的复合价格变化。两个端点均须有成交 |

T 为信号日。每只股票近 252 个市场交易日须有至少 240 个有效成交日，最近 21 日连续有效。跳月策略即使遇到全池下跌，也会列出过去跌得较少的股票。列表最多十只，分数等于表中指标乘以 100，分数相同时依股票代码排序。年内收盘区间位置、距最高收盘的回撤和近期波动作为解释指标另行展示。

## 原始依据与本地实现

George 和 Hwang（2004）用月末价格与过去一年的最高价之比排列美股，比较赢家和输家组合的后续表现。文中主要比较前后 30% 的六个月持有组合，描述性表和回归检验对建仓延迟的处理也有区别。本项目用 252 个交易日近似一年，次日开盘起持有前十名 20 个交易日。王明涛、黎单对 A 股的研究在全样本未发现该策略取得显著正收益，部分月份与市场状态的结果有差异。因此本地复验保留全部月份。[原论文](https://www.bauer.uh.edu/tgeorge/papers/gh4-paper.pdf) · [《证券市场导报》A 股实证](https://www.szse.cn/aboutus/research/secuities/documents/P020180328493450018869.pdf)

Jegadeesh 和 Titman（1993）研究按过去表现构造赢家、输家组合。这里跳过最近一个月的形成期参考 Kenneth French 数据库的 prior 2–12 月收益口径。French 按自然月、规模和收益分组并计算市值加权多空差；本项目在固定 A 股样本中按交易日计算，只持有排名靠前的股票。MSCI 的机构方法同样剔除最近一个月，同时使用 6 和 12 个月长的完整收益窗口、无风险利率、波动率及标准化。我们的跳月收益只检验简单价格动量，可用作高点强度的对照。[原始动量论文](https://doi.org/10.1111/j.1540-6261.1993.tb04702.x) · [French 因子定义](https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/data_library/det_mom_factor.html) · [MSCI 方法第 2.2 节](https://www.msci.com/indexes/documents/methodology/2_MSCI_Momentum_Indexes_Methodology_20250417.pdf)

实现时核对了 QuantConnect LEAN 的滚动最大值、窗口预热和收益率分母定义。LEAN 源文件采用 Apache 2.0 许可证。本项目用自己的行情结构独立编写计算，运行时只依赖 Python 标准库。论文与指数文档作为方法出处引用。[LEAN Maximum 源码](https://github.com/QuantConnect/Lean/blob/master/Indicators/Maximum.cs) · [LEAN RateOfChange 源码](https://github.com/QuantConnect/Lean/blob/master/Indicators/RateOfChange.cs)

近期研究也影响了本地的对照设计。Liu 等人把 A 股收益按有无新闻分解，发现新闻日涨幅的延续和无新闻日的反转可以相互抵消。MSCI 在 2025 年的 A 股研究中指出，规模、流动性及估值暴露会影响因子表现。因此本项目分别记录两个股票池的结果，保留方向相反的观察。2026 年的全球机构研究还比较了贴近高点与传统动量，其信息系数衡量未来六个月收益。本地排名使用 20 日持有期，单独核验这一时间尺度。[2025 年 A 股研究](https://www.cfrn.com.cn/uploads/master/paper/20250328/67e684f9785e7.pdf) · [MSCI 中国因子研究](https://www.msci.com/research-and-insights/paper/are-you-really-capturing-the-right-factors-unlocking-deeper-insights-in-china-a-share-factor-investing) · [2026 年 52 周高点比较研究](https://www.informedmomentum.com/wp-content/uploads/2026/04/IMC-Buy-High-Sell-Higher-Evaluating-the-52-week-high-signal-1.pdf)

## 两组已研究股票池的复验

每组固定 120 只股票。原起点、274 日共同预热以及交易成本沿用项目的冻结方案。各期按同日可测股票等权，以满足基本交易历史要求的同日全池为基准，买卖各计 10 基点。入场或退出不可测的股票单列。持续上涨要求持有第 5、10、20 日均覆盖成本且第 20 日收盘高于第 5 日。命中率和净收益均按日期等权。[历史样本与取样规则](holdout-protocol.md)

| 股票池 | 策略 | 原起点期数 | 路径可测 / 入选 | 持续上涨命中率 | 平均净收益 | 平均净超额与约 95% 区间（百分点） | 20 个起点的净超额中位数（百分点） | 正超额起点 |
| --- | --- | ---: | ---: | ---: | ---: | --- | ---: | ---: |
| 历史沪深 300，2020–2023 | 52 周高点强度 | 48 | 478 / 480 | 17.99% | +0.09% | −0.12 [−1.61, +1.45] | +0.84 | 19 / 20 |
| 历史沪深 300，2020–2023 | 跳月截面动量 | 48 | 477 / 480 | 22.89% | +1.54% | +1.33 [−0.25, +2.82] | +1.23 | 20 / 20 |
| 同期中证 500，2025–2026 | 52 周高点强度 | 21 | 207 / 210 | 23.07% | +1.59% | +0.80 [−1.69, +3.24] | +1.15 | 16 / 20 |
| 同期中证 500，2025–2026 | 跳月截面动量 | 21 | 208 / 210 | 20.11% | −0.08% | −0.87 [−5.21, +3.41] | −0.59 | 0 / 20 |

起点测试将首次观察日移动 0 至 19 个市场交易日，每个起点随后每隔 20 日选股。各起点共享行情，首尾覆盖日期也会变化。原起点区间使用连续三期循环区组重采样，四个区间均覆盖零。高点强度在两个股票池中的多数起点录得正净超额，但历史沪深样本的原起点为负。跳月动量在两组样本的方向相反。这些股票池的历史表现已经用于前期研究，后续可在尚未观察的日期前瞻记录两种规则。

## 本地复算

```powershell
uv run --locked quant-assistant screen --csv data/hs300-20261127.csv --strategy high52
uv run --locked quant-assistant evaluate --csv data/hs300-cohort-20241231.csv --strategy momentum_12_1
uv run --locked python -m quant_assistant.factor_study --data-dir data --out data/factor-validation.json
```

最后一条读取 `data/holdouts/earlier` 和 `data/holdouts/other_stocks` 的冻结名单与本地行情，输出原起点结果、区间和每个起点的期数与配对超额。单策略 `evaluate` 默认从该规则所需的最短预热期开始；上述两池复验按共同的原起点比较。
