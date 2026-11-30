# 低位观察页的开源参考与信号验证

2026 年 11 月 30 日核对了以下三个项目。星数取自各仓库当次 GitHub API 响应的 `stargazers_count`，只描述项目关注度。界面和策略计算在本项目内独立实现，外部源码、图表及截图通过链接查阅。

| 开源项目 | GitHub 星数 | 仓库标明的许可证 | 核对的实现 |
| --- | ---: | --- | --- |
| Freqtrade | 57,399 | GPL-3.0 | 绘图函数将行情、指标与交易标记放在主图，将成交量与其他指标放在副图。FreqUI 分设交易详情与运行概览。[仓库元数据](https://api.github.com/repos/freqtrade/freqtrade) · [绘图源码](https://github.com/freqtrade/freqtrade/blob/develop/freqtrade/plot/plotting.py) · [官方界面及说明](https://www.freqtrade.io/en/stable/freq-ui/#trade-view) · [交易页截图](https://www.freqtrade.io/en/stable/assets/freqUI-trade-pane-dark.png) |
| QuantConnect LEAN | 22,786 | Apache-2.0 | 唐奇安通道分别以窗口内日线最高、最低成交价更新上下沿，`IsReady` 表示两个窗口都已有足够的数据。[仓库元数据](https://api.github.com/repos/QuantConnect/Lean) · [指标源码](https://github.com/QuantConnect/Lean/blob/master/Indicators/DonchianChannel.cs) · [官方用法](https://www.quantconnect.com/docs/v2/writing-algorithms/indicators/supported-indicators/donchian-channel) |
| QuantStats | 7,922 | Apache-2.0 | 报告支持策略与基准收益序列，列示收益、回撤与风险，并给出可导出的完整 HTML 示例。[仓库元数据](https://api.github.com/repos/ranaroussi/quantstats) · [报告源码](https://github.com/ranaroussi/quantstats/blob/main/quantstats/reports.py) · [作者的示例报告](https://rawcdn.githack.com/ranaroussi/quantstats/main/docs/tearsheet.html) |

## 对低位筛选的取舍

- **先找价格位置，再看触发证据。** 沿用交易详情与概览分开的交互顺序。候选列表看距年高、区间位置和回升幅度；点进个股后核查信号日、确认条件、突破参考价与短期波动。个股图上的收盘信号和收益检验中的次日开盘入场采用各自的日期。
- **提前固定参照线。** 借用 LEAN 的滚动通道定义，研究“低位首次突破”。比较今日收盘时使用昨天收盘后已经固定的 20 日上沿。取今天盘中高点更新后的上沿来与今天收盘比较，会让严格向上突破永远无法发生。
- **验证结果放回筛选流程。** 借用 QuantStats 同期对照的阅读顺序，先看策略和基准各自的收益，然后看差值、样本量与风险。本项目统计离散选股事件，表内展示各期的平均净收益、净超额和有信号期数；最大回撤需要可执行的完整组合净值。

## 新信号与原规则如何比较

`low_breakout` 要求今日收盘处于最近 252 个市场交易日收盘区间的下方 45% 内，且距区间最高收盘至少回撤 10%。最近 252 日内至少有 240 日成交，最近 22 日逐日有成交，以便同时判断今天与昨天的突破。今日收盘必须严格超过**此前 20 日最高成交价**，昨日收盘必须低于或等于其自身此前 20 日的最高成交价。连续两天突破只记录第一天。

按 `100 × (1 − 年内收盘区间位置)` 从高到低排序，最多十只。突破参考价为信号日之前 20 日的最高后复权价格，突破幅度为“信号日收盘 ÷ 参考价 − 1”。复盘时可单独观察后续是否收回该线以下。这里整个收益检验按原约定持有 20 日，突破线没有作为止损价或委托价参与计算。LEAN 提供了通道计算的技术依据；低位门槛、首次条件、排序及 20 日持有期均属于本项目的研究设定。

固定两组既有历史股票池，在原观察起点及另外 19 个起点复算。每个信号日先确定名单，次日开盘入场，第 20 日收盘退出，买卖各计 10 基点。下表的原起点结果按有可测候选的信号日等权；20 种起点共享行情。与原低位反弹的配对仅取两规则均有可测候选的日期。[冻结样本和成本约定](holdout-protocol.md) · [可重算的结果](../src/quant_assistant/sample/factor-validation.json)

| 既有股票池 | 原起点有信号期 / 总期 | 入选 / 路径可测 | 持续上涨命中率 | 20 日平均净收益 | 净超额及约 95% 区间（百分点） | 20 个起点超额中位数（百分点） | 正超额起点 |
| --- | ---: | ---: | ---: | ---: | --- | ---: | ---: |
| 历史沪深 300，2020–2023 | 25 / 48 | 70 / 70 | 22.93% | −2.77% | −3.33 [−6.42, −0.22] | −1.00 | 3 / 20 |
| 同期中证 500，2025–2026 | 6 / 21 | 11 / 11 | 38.89% | −0.07% | −3.64 [−6.59, −0.66] | −2.97 | 6 / 20 |

在与原低位反弹共同有信号的 25 期和 6 期，首次突破的持续上涨命中率差分别为 +4.78、+9.07 个百分点，20 日平均净收益差分别为 −1.42、−2.54 个百分点。四个配对差的区组重采样区间均跨零。首次突破在大多数起点落后于同期股票池，因此产品将其作为可核查的观察信号。中证样本只有 11 个事件，38.89% 是各信号日等权的命中率。

```powershell
python run.py screen --csv data/hs300-20261127.csv --strategy low_breakout
python run.py factor-study --data-dir data --out data/factor-validation.json
```
