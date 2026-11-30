# A 股低位回升量化助手

从沪深 A 股筛选低位回升、接近 52 周高点和跳月动量候选。看板将信号前的涨幅、波动与策略的历史检验结果放在一起，走势图展示选股时可见的最近 252 个市场交易日。

## 在另一台电脑打开

```sh
git clone https://github.com/Besokusor/QuantitativeAssistant.git
cd QuantitativeAssistant
```

**直接查看**　双击仓库根目录的 `index.html`。浏览器即可离线查看 2026-11-27 的候选、走势图、低位门槛实验和新策略研究。页面标出的信号日期是这份历史快照的截止日。

**运行筛选**　安装 Python 3.10 或更新版本后，在仓库根目录运行以下命令。Windows 可用 `py`，macOS 和 Linux 可将 `python` 换为 `python3`。这些操作只使用标准库。

```sh
python run.py screen --demo
python run.py dashboard
```

服务地址为 [本地看板](http://127.0.0.1:8765/)。全新工作副本自动展示附带快照。将自己的筛选结果导出至 `data/` 后，服务读取该目录。下例使用合成行情体验完整流程，也可将 `--demo` 换为 `--csv 你的行情.csv`。不同股票池可分别保存到不同目录，并用 `dashboard --data-dir 目录` 选择。

```sh
python run.py screen --demo --out data/candidates-demo.csv
python run.py export-dashboard --data-dir data --out my-dashboard.html
```

**复算研究**　仓库内置两个历史股票池的逐起点研究结果。重新下载日线需要网络及 BaoStock，可用下方 uv 命令准备行情，再运行以下命令。门槛实验比较两种回升策略在 20 个选股起点下的表现。新策略复验使用相同的历史股票池、成交及成本口径。[低位门槛实验](docs/gate-study.md) · [新策略来源和结果](docs/factor-strategies.md)

```sh
uv run --locked --extra market quant-assistant validate --fetch
python run.py gate-study
python run.py factor-study
```

## 本地看板

```powershell
uv run --locked quant-assistant dashboard
```

按 Ctrl+C 停止，在其他端口运行可加 `--port`。以下命令下载行情并生成自己的结果。可将示例中的日期改为需要的区间。

```powershell
uv run --locked --extra market quant-assistant fetch --hs300 --start 2025-06-01 --end 2026-11-27 --out data/hs300-20261127.csv
uv run --locked quant-assistant screen --csv data/hs300-20261127.csv --out data/candidates-20261127.csv
uv run --locked --extra market quant-assistant validate --fetch
```

首次验证会按历史成分名单下载两个独立样本，单股日线保存到本地，随后可用 `uv run --locked quant-assistant validate` 离线重算。诊断数据的重建命令和样本见[跑输原因分析](docs/diagnosis.md)。选样规则、比较指标和通过标准见[留出验证约定](docs/holdout-protocol.md)。

首次留出检验中，新规则相对原低位反弹规则的配对命中率分别提高 1.76 和 2.72 个百分点，两组区间均跨过零。各期覆盖、平均净超额和同期全池命中率详见[样本外验证结果](docs/holdout-results.md)。

本轮在另取的 180 只股票中验证行业与基本面双确认。8 个共同可测期的命中率为 26.04%，同期股票池为 19.52%，差值区间跨零。20 日平均净超额为 −1.35 个百分点。[双确认留出结果与个股复盘](docs/confirmation-results.md)

## 运行

以下示例通过 uv 使用 Python 3.10 或更高版本。以下命令在仓库根目录运行。

```powershell
uv run --locked quant-assistant screen --demo
uv run --locked --extra market quant-assistant screen --hs300 --top 10 --out data/candidates.csv
```

第一行用合成行情演示筛选。第二行通过 BaoStock 获取真实的沪深 300 成分和后复权日线，输出最近可用收盘日每套策略的前 10 名，并列出重复入选的股票。行情接口免 API key，实际行情日期会显示在结果首行。可以用 `--strategy trend` 单独运行一种策略，或用 `--as-of YYYY-MM-DD` 检查过去某次收盘。

**自选股票和历史验证**

```powershell
uv run --locked --extra market quant-assistant fetch --symbols sh.600000 sz.000001 sz.000858 --start 2022-01-01 --end 2025-12-31 --out data/watchlist.csv
uv run --locked quant-assistant screen --csv data/watchlist.csv --as-of 2025-12-31
uv run --locked quant-assistant evaluate --csv data/watchlist.csv --horizon 20 --cost-bps 10
```

示例代码用于演示输入格式。下面的检验使用 2022 年末的成分名单，从 2022 年初开始积累历史行情，随后跟踪这批股票。

```powershell
uv run --locked --extra market quant-assistant fetch --hs300 --pool-date 2022-12-30 --start 2022-01-01 --end 2025-12-31 --out data/hs300-cohort.csv
uv run --locked quant-assistant evaluate --csv data/hs300-cohort.csv --top 10 --horizon 20 --out data/comparison.csv
```

## 一只股票怎样入选

四种回升规则使用复权收盘价，52 周高点强度还用到复权日线最高价。先取截至信号日最近 252 个市场交易日，以股票池中出现过的日期合并得到交易日历。个股在这段时间内须至少有 240 个成交日，最近 21 个交易日必须每天有有效收盘和正成交量。

以下四套低位策略都要求（当前价 − 区间最低收盘）/（区间最高收盘 − 区间最低收盘）不超过 45%，且当前价比区间最高收盘至少低 10%，同时高于 20 日收盘均价。另两套全池策略保留交易历史覆盖要求，分别按收盘与年内盘中高点的比值、跳过近月的累计收益排名。[全池策略的公式与证据](docs/factor-strategies.md)

| 策略 | 额外的入选条件 | 如何排名 |
| --- | --- | --- |
| 低位反弹 `recovery` | 最近 5 日、20 日涨幅均为正 | 低位程度 40 分、5 日回升 20 分、20 日回升 25 分、低波动 15 分 |
| 中期趋势回调 `trend` | 最近 5 日上涨，跳过最近 21 个交易日后，过去 6 个月与 12 个月收益的均值为正 | 将两期平均收益除以一年年化波动率（分母最低 5%），按所得比值从高到低排序 |
| 低波动回升 `defensive` | 最近 20 日上涨 | 按一年年化波动率从低到高排列 |
| 连续回升 `improved` | 前后两个 10 日区间均上涨，剔除最大单日涨幅后仍上涨 | 上涨日占比、剔除最佳日后的净推进幅度占总波幅的比例各占一半 |

反弹策略的低位项按 `1 − 区间位置` 计分。5 日和 20 日涨幅分别到 8% 和 15% 时取得该项满分。短期波动取近 20 个日简单收益的样本标准差乘以 √252，波动项从零波动的 15 分线性降至 50% 及以上的 0 分。

趋势策略按每月 21 个交易日近似，使用 T−21 日收盘分别对 T−147、T−273 日收盘计算两期累计收益，共需 274 个交易日。趋势及防御策略都用最近 253 个收盘计算一年波动率，并要求至少 230 个相邻交易日收益有效。趋势分数为 `100 × 比值 / (1 + 比值)`，防御分数为 `100 / (1 + 年化波动率)`。每个分数只用于同一策略内排序。这些观察窗口和阈值是可检验的初始设定，上涨概率尚需独立校准。

## 研究依据

行业与基本面双确认保留价格规则的排序，同时要求至少三只其他同行的 20 日涨幅中位数强于同期股票池、最新可核查财报的营收与归母利润同比均增长且归母盈利。命令只使用信号日前可得的财务数值。使用真实日线及沪深 A 股代码时可运行以下命令。

```powershell
uv run --locked --extra market quant-assistant confirm-screen --csv data/hs300-20261127.csv --out data/candidates-confirmed.csv
uv run --locked --extra market quant-assistant confirm-study --fetch
uv run --locked --extra market python -m quant_assistant.relapse
uv run --locked quant-assistant dashboard
```

新增留出股票由 2024 年末的中证 500 历史成分和上一轮的两份排除名单生成。首次从空目录复现时先按上文准备两组旧留出数据，生成 `data/holdouts/{earlier,other_stocks}/members.csv`。已有新样本行情时可省略 `--fetch`，财报及行业数据缓存于 `data/company-cache`。在看板的“样本外验证”和“策略诊断”中可查看配对差、信息覆盖及个股报表依据。[预设检验方案](docs/confirmation-protocol.md) · [回落个股复盘](docs/relapses.md)

研究笔记将 A 股反转论文、MSCI 动量方法、标普低波动方法和机构在中国市场的实证结果逐项对应到代码，并列出与原始研究的差异。MSCI 观察到，截至 2025 年 6 月的 15 年里，中国 A 股动量指数年化主动收益为负。因此助手保留独立的本地历史检验，也允许一套策略在某日给出空名单。[研究笔记](docs/research.md) · [MSCI 中国 A 股研究](https://www.msci.com/research-and-insights/paper/are-you-really-capturing-the-right-factors-unlocking-deeper-insights-in-china-a-share-factor-investing)

## 历史检验怎样读

默认同时评估六套价格策略，在第 274 个交易日收盘产生第一组信号，保持观察日期一致。单独指定策略时，从该策略所需的最短预热期开始。默认每隔 20 个交易日筛选一次，次日开盘入场，第 20 个交易日收盘退出。持有期至少为 2 个交易日。区间互不重叠，默认买入和卖出各计 10 基点成本，单个样本净收益为 `卖出收盘价 × (1 − 单边费率) / [买入开盘价 × (1 + 单边费率)] − 1`。

连续回升的研究依据、价格路径公式及其与论文原方法的差异见[改进规则说明](docs/improved-method.md)。`evaluate` 比较持有期收益，`validate` 另外检查第 5、10、20 日的收盘表现来衡量上涨是否持续。

- **平均净收益和胜率**按可测候选逐个统计。进场或退出日缺行情、停牌，或进场遇到向上一字、退出遇到向下一字时，将该样本计入“未能计量”。一字价格是日线近似，长期停牌与退市造成的缺失可能抬高可测收益。
- **平均超额**先计算每期可测候选的平均净收益，再减去同日满足历史覆盖条件、同样可测的股票池等权净收益，最后对有配对数据的各期等权。这个对照衡量相对于输入股票池的增量。无候选期单独计数。
- **股票池日期**会影响解释。`fetch --hs300` 默认使用截止日的成分，直接拿这份名单回看往年会引入未来成分信息。`--pool-date` 可事先固定名单。历史检验衡量固定样本的信号表现，未模拟指数逐日调仓、个股逐笔成交或组合净值。实盘应用前仍需独立样本外检验。

## 自备行情

CSV 采用 UTF-8（支持 BOM），日期格式为 `YYYY-MM-DD`。开高低收使用同一复权口径，成交量单位为股，停牌可以用昨收填入四个价格并将成交量置零。请保留停牌行，尤其是只有一只股票时，缺失整天的行情会使交易日历缩短。系统校验重复日线、价格区间和非有限数值。BaoStock 的成交状态与复权字段见[官方日线说明](https://www.baostock.com/mainContent?file=stockKData.md)。

个别股票的早期记录可能带有未复权标记。若这些记录都位于可用后复权历史之前，下载器会报告代码、日期、行数，并从可用后复权日开始保留行情。整段没有后复权数据或后复权区间内混用口径时，该次下载会报错。

```csv
date,symbol,open,high,low,close,volume
2025-01-02,DEMO.A,10,10.2,9.9,10.1,123000
```

筛选导出的 CSV 每行对应一个策略下的一只股票，含 `strategy,rank,symbol,date,score,range_position,drawdown,rebound,momentum,volatility`，另附适用策略的 `trend_6m,trend_12m,long_volatility`。收益、波动和区间位置均以小数表示，例如 `0.05` 表示 5%。

测试随仓库提供。在仓库根目录运行以下命令。

```powershell
uv run --locked python -m unittest discover -s tests -v
```
