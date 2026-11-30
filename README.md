# A 股低位回升量化助手

默认查看仍处于年内低位、已经出现回升条件的 A 股。每只股票可核查区间位置、回撤、近期涨幅和波动，并对照该策略的历史表现。全池强度和跳月动量可以单独查看。[界面与策略参考](docs/opensource-design.md)

## 在另一台电脑打开

```sh
git clone https://github.com/Besokusor/QuantitativeAssistant.git
cd QuantitativeAssistant
```

**获取最新真实行情**　Windows 双击根目录的 `启动看板.cmd`，macOS 双击 `启动看板.command`，Linux 运行 `sh 启动看板.command`。浏览器打开后，点击首页的 **一键更新**。保持启动器窗口打开，页面会显示进度，完成后自动选中最近交易日。已有 Python 3.10+ 的电脑也可直接运行 `python run.py dashboard --open`。

**筛选全 A 股**　本机看板默认选择「全 A 股（沪深北）」，覆盖沪深主板、科创板、创业板和北交所的普通 A 股。停牌股保留在名单中，B 股、基金和存托凭证不计入。系统按信号日核对各交易所家数，再把三地股票放在同一池运行七套价格策略。可在日期旁下载完整名单及当日行情，包含数据来源、窗口内日线条数、覆盖状态、是否成交、后复权开高低收和成交股数。停牌股当日价格留空。候选和走势图保存在 `data/pools/mainland_a`。也可切回「沪深 A 股」或「沪深 300」使用行业与基本面双确认。

沪深使用 BaoStock 的当日证券名单、交易状态和后复权日线。北交所使用交易所公布的上市公司名单、上市日期和每日成交家数，历史价格采用新浪财经的日线及当日有效后复权因子。如果新浪日线在上市后的交易日出现缺口，系统用搜狐历史成交日期交叉核对。核对失败时会提示重试。首次更新最多回看 274 个交易日，按股票缓存，失败可重试。上市时间短或近期停牌的股票会按各策略的行情要求判断能否入选。[北交所上市公司](https://www.bse.cn/nq/listedcompany.html) · [北交所每日统计](https://www.bse.cn/static/statisticdata.html) · [新浪财经北交所个股行情示例](https://finance.sina.com.cn/realstock/company/bj920982/nc.shtml)

**看盘中个股**　在候选详情点「看盘中行情」，或展开「盘中行情」输入六位股票代码。支持沪深个股及北交所现行 `920` 代码，面板可见时每 15 秒查询所选股票。最新价采用未复权人民币价格，旁边显示供应商给出的北京时间。请用行情时间判断新鲜度。盘中报价单独展示，收盘策略继续用完整后复权日线计算。默认使用腾讯公开报价，适合本机按需查看，商业展示和行情分发需核对授权。[北交所行情许可公示](https://www.bse.cn/application/Licensing_unit.html)

如已有 TuShare Pro 的「A 股日线 RT」权限，可关闭旧看板服务，在启动环境设置 `QUANT_QUOTE_SOURCE=tushare` 和 `TUSHARE_TOKEN`，再重新启动。令牌只由本机服务读取。该权限提供沪深北盘中快照，分钟 K 线属于另一项权限。[实时快照接口](https://tushare.pro/document/1?doc_id=372) · [权限表](https://tushare.pro/document/1?doc_id=290)

启动器优先使用本机 Python。在支持的 x86-64 和 ARM64 系统上，缺少可用 Python 和 uv 时，会下载并校验固定版本的 uv，通过它准备项目环境。直接用 Python 启动时，缺少的 BaoStock 依赖会在第一次点击更新时安装到数据目录的专用环境中。首次准备环境需要访问 GitHub、PyPI，收盘更新需要连接所选股票池的行情和财报数据源。

更新以上海时间和交易日历确定收盘日期。盘中、周末和节假日使用最近已收盘的交易日。当天收盘后，如果沪深当日日线尚未入库，全 A 股更新会核对上一收盘日，并显示实际信号日期。如果市场名单、行情或交易状态核对失败，页面会提示重试。所选股票池的策略全部运行完毕后，候选、走势图和全 A 名单在同一笔数据库事务中发布。重跑失败时，页面和下载链接继续读取上次成功的结果。

**离线阅读**　双击 `index.html` 可直接查看随仓库附带的历史快照。页面标出的信号日期是快照截止日。在这份静态文件上点击「一键更新」会显示打开本机服务的方法。

**运行筛选**　安装 Python 3.10 或更新版本后，在仓库根目录运行以下命令。Windows 可用 `py`，macOS 和 Linux 可将 `python` 换为 `python3`。这些操作只使用标准库。

```sh
python run.py screen --demo
python run.py dashboard
```

默认服务地址为 [本地看板](http://127.0.0.1:8765/)。启动器会自动打开实际地址，默认端口被其他程序占用时会换用空闲端口。全新工作副本需先更新全 A 股才能查看其候选，也可选择沪深 300 查看随附快照。下例使用合成行情体验完整流程，也可将 `--demo` 换为 `--csv 你的行情.csv`。可用 `python run.py dashboard --data-dir data/pools/mainland_a` 直接打开全 A 目录。看板会识别快照所属股票池，并将更新写回该池。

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

以下四套低位策略都要求（当前价 − 区间最低收盘）/（区间最高收盘 − 区间最低收盘）不超过 45%，且当前价比区间最高收盘至少低 10%，同时高于 20 日收盘均价。低位首次突破沿用低位门槛，另外核对近 22 日成交及今天首次收盘越过此前 20 日盘中高点。另两套全池策略保留交易历史覆盖要求，分别按收盘与年内盘中高点的比值、跳过近月的累计收益排名。[全池策略的公式与证据](docs/factor-strategies.md)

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

新增留出股票由 2024 年末的中证 500 历史成分和上一轮的两份排除名单生成。首次从空目录复现时先按上文准备两组旧留出数据，生成 `data/holdouts/{earlier,other_stocks}/members.csv`。已有新样本行情时可省略 `--fetch`，财报及行业数据缓存于 `data/company-cache`。候选详情列出验证结论和实际研究样本。现有价格策略研究使用历史沪深 300 和中证 500 两组样本，各 120 只。完整报告在打开时加载。候选页底部的「研究报告」收录策略诊断和样本外验证。[预设检验方案](docs/confirmation-protocol.md) · [回落个股复盘](docs/relapses.md)

研究笔记将 A 股反转论文、MSCI 动量方法、标普低波动方法和机构在中国市场的实证结果逐项对应到代码，并列出与原始研究的差异。MSCI 观察到，截至 2025 年 6 月的 15 年里，中国 A 股动量指数年化主动收益为负。因此助手保留独立的本地历史检验，也允许一套策略在某日给出空名单。[研究笔记](docs/research.md) · [MSCI 中国 A 股研究](https://www.msci.com/research-and-insights/paper/are-you-really-capturing-the-right-factors-unlocking-deeper-insights-in-china-a-share-factor-investing)

## 历史检验怎样读

默认同时评估七套价格策略，在第 274 个交易日收盘产生第一组信号，保持观察日期一致。单独指定策略时，从该策略所需的最短预热期开始。默认每隔 20 个交易日筛选一次，次日开盘入场，第 20 个交易日收盘退出。持有期至少为 2 个交易日。区间互不重叠，默认买入和卖出各计 10 基点成本，单个样本净收益为 `卖出收盘价 × (1 − 单边费率) / [买入开盘价 × (1 + 单边费率)] − 1`。

连续回升的研究依据、价格路径公式及其与论文原方法的差异见[改进规则说明](docs/improved-method.md)。`evaluate` 比较持有期收益，`validate` 另外检查第 5、10、20 日的收盘表现来衡量上涨是否持续。

- **平均净收益和胜率**按可测候选逐个统计。进场或退出日缺行情、停牌，或进场遇到向上一字、退出遇到向下一字时，将该样本计入“未能计量”。一字价格是日线近似，长期停牌与退市造成的缺失可能抬高可测收益。
- **平均超额**先计算每期可测候选的平均净收益，再减去同日满足历史覆盖条件、同样可测的股票池等权净收益，最后对有配对数据的各期等权。这个对照衡量相对于输入股票池的增量。无候选期单独计数。
- **股票池日期**会影响解释。`fetch --hs300` 默认使用截止日的成分，直接拿这份名单回看往年会引入未来成分信息。`--pool-date` 可事先固定名单。历史检验衡量固定样本的信号表现，未模拟指数逐日调仓、个股逐笔成交或组合净值。实盘应用前仍需独立样本外检验。

## 自备行情

看板可直接更新沪深北普通 A 股的收盘行情。若已有券商提供的完整复权日线，也可以用 `python run.py screen --csv 全A日线.csv` 对输入股票池运行七套价格策略，北交所股票可用 `bj.920xxx` 表示。自行导入时应按目标交易日准备股票名单。

CSV 采用 UTF-8（支持 BOM），日期格式为 `YYYY-MM-DD`。开高低收使用同一复权口径，成交量单位为股，停牌可以用昨收填入四个价格并将成交量置零。请保留停牌行，尤其是只有一只股票时，缺失整天的行情会使交易日历缩短。系统校验重复日线、价格区间和非有限数值。BaoStock 的成交状态与复权字段见[官方日线说明](https://www.baostock.com/mainContent?file=stockKData.md)。

个别股票的早期记录可能带有未复权标记。若这些记录都位于可用后复权历史之前，下载器会报告代码、日期、行数，并从可用后复权日开始保留行情。整段没有后复权数据或后复权区间内混用口径时，该次下载会报错。

```csv
date,symbol,open,high,low,close,volume
2025-01-02,DEMO.A,10,10.2,9.9,10.1,123000
```

筛选导出的 CSV 每行对应一个策略下的一只股票，含 `strategy,rank,symbol,date,score,range_position,drawdown,rebound,momentum,volatility`，另附适用策略的 `trend_6m,trend_12m,long_volatility`。收益、波动和区间位置均以小数表示，例如 `0.05` 表示 5%。

在仓库根目录运行 Python 回归测试。如已安装 Node.js 18 或以上版本，还可检查看板的交互。

```powershell
uv run --locked python -m unittest discover -s tests -v
node --test tests/web_dashboard.test.cjs
```
