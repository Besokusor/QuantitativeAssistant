"""Command-line entry points for daily screening and historical signal checks."""

import argparse
from collections import Counter
from dataclasses import asdict, fields
from datetime import date, timedelta
from pathlib import Path
import sys

from .data import demo_bars, read_bars, write_bars, write_csv
from .evaluation import evaluate
from .market_time import shanghai_today as _today
from .prices import PriceDataError, fetch_hs300, fetch_prices
from .snapshots import store_screen
from .signals import STRATEGIES, STRATEGY_LOOKBACK, STRATEGY_NAMES, Bar, Candidate, ScreeningWindow


def _day(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("日期格式应为 YYYY-MM-DD") from exc


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("请输入正整数")
    return number


def _sources(parser: argparse.ArgumentParser, *, local: bool, online: bool, demo: bool = True) -> None:
    group = parser.add_mutually_exclusive_group(required=True)
    if local:
        group.add_argument("--csv", type=Path, help="本地复权日线 CSV 路径")
        if demo:
            group.add_argument("--demo", action="store_true", help="使用内置合成行情")
    if online:
        group.add_argument("--hs300", action="store_true", help="在线获取指定日期的沪深 300 成分股行情")
        group.add_argument("--symbols", nargs="+", metavar="CODE", help="在线获取自选沪深股票，如 sh.600000 sz.000001")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="quant-assistant", description="A 股低位回升研究助手")
    commands = parser.add_subparsers(dest="command", required=True)
    screen = commands.add_parser("screen", help="收盘后筛选低位回升股票")
    _sources(screen, local=True, online=True)
    screen.add_argument("--as-of", type=_day, help="信号截止日，在线默认为上海当天，本地默认为文件末日")
    screen.add_argument("--top", type=_positive_int, default=10, help="最多显示的候选数（默认 10）")
    screen.add_argument("--out", type=Path, help="保存候选及评分因子为 CSV")

    fetch = commands.add_parser("fetch", help="将 BaoStock 后复权日线保存为本地 CSV")
    _sources(fetch, local=False, online=True)
    fetch.add_argument("--start", required=True, type=_day, help="区间起点（含）")
    fetch.add_argument("--end", type=_day, help="区间终点（含），默认上海当天")
    fetch.add_argument("--pool-date", type=_day, help="固定沪深 300 成分股的日期，默认等于 --end")
    fetch.add_argument("--out", required=True, type=Path, help="行情 CSV 路径")

    check = commands.add_parser("evaluate", help="检验历史信号的后续收益")
    _sources(check, local=True, online=False)
    check.add_argument("--as-of", type=_day, help="只使用该日期及之前的行情")
    check.add_argument("--top", type=_positive_int, default=10, help="每个信号日最多入选几只股票")
    check.add_argument("--horizon", type=_positive_int, default=20, help="持有交易日数，至少 2 日（默认 20）")
    check.add_argument("--cost-bps", type=float, default=10, help="单边综合交易成本，单位基点（默认 10）")
    check.add_argument("--out", type=Path, help="将各策略在相同参数下的检验结果保存为 CSV")
    dashboard = commands.add_parser("dashboard", help="在本机打开候选股和样本外验证看板")
    dashboard.add_argument("--data-dir", type=Path, help="候选行情和研究结果目录；默认 data，无本地结果时展示附带快照")
    dashboard.add_argument("--port", type=int, default=8765, help="本机监听端口，默认 8765")
    dashboard.add_argument("--open", action="store_true", help="启动后在默认浏览器打开看板")
    export = commands.add_parser("export-dashboard", help="导出可离线打开的单文件 HTML 看板")
    export.add_argument("--data-dir", type=Path, default=Path("data"))
    export.add_argument("--out", type=Path, required=True, help="输出 .html 路径")
    factors = commands.add_parser("factor-study", help="重算 52 周高点与跳月截面动量的两个历史样本")
    factors.add_argument("--data-dir", type=Path, default=Path("data"))
    factors.add_argument("--out", type=Path, help="输出研究结果，默认在数据目录内")
    gates = commands.add_parser("gate-study", help="比较三种低位门槛在 20 种选股起点下的结果")
    gates.add_argument("--data-dir", type=Path, default=Path("data"))
    gates.add_argument("--out", type=Path, help="逐起点 CSV，默认写入数据目录")
    validation = commands.add_parser("validate", help="使用预先固定的两个留出样本验证持续上涨表现")
    validation.add_argument("--data-dir", type=Path, default=Path("data"))
    validation.add_argument("--fetch", action="store_true", help="从 BaoStock 获取固定样本，支持中断后继续")
    study = commands.add_parser("confirm-study", help="在新增中证 500 留出样本上检验行业与基本面确认")
    study.add_argument("--data-dir", type=Path, default=Path("data"))
    study.add_argument("--fetch", action="store_true", help="取得冻结成分和行情，复用已有单股缓存")
    confirmed = commands.add_parser("confirm-screen", help="用历史行业和已披露财报筛选低位回升候选")
    _sources(confirmed, local=True, online=True, demo=False)
    confirmed.add_argument("--as-of", type=_day, help="截至该日的最近交易日")
    confirmed.add_argument("--top", type=_positive_int, default=10)
    confirmed.add_argument("--data-dir", type=Path, default=Path("data"), help="行业和财报缓存目录的父目录")
    confirmed.add_argument("--out", type=Path, help="导出含同行与财报依据的候选 CSV")
    for command in (screen, check):
        command.add_argument("--strategy", choices=("all", *STRATEGIES), default="all",
                             help="分别运行全部策略（默认），或指定一种策略")
    return parser


def _online(args: argparse.Namespace, start: date, end: date) -> list[Bar]:
    if end > _today():
        raise ValueError("在线行情截止日不能晚于上海当天")
    pool_date = getattr(args, "pool_date", None)
    if args.hs300:
        return fetch_hs300(start, end, pool_date=pool_date)
    if pool_date is not None:
        raise ValueError("--pool-date 仅适用于 --hs300")
    return fetch_prices(args.symbols, start, end)


def _bars(args: argparse.Namespace) -> tuple[list[Bar], str]:
    if getattr(args, "demo", False):
        return demo_bars(), "合成演示数据"
    if args.csv:
        return read_bars(args.csv), str(args.csv)
    end = args.as_of or _today()
    source = "沪深 300 成分股" if args.hs300 else "自选股票池"
    return _online(args, end - timedelta(days=455), end), f"BaoStock · {source}"


def _percent(value: float | None) -> str:
    return "无可测样本" if value is None else f"{value:.2%}"


def _screen(args: argparse.Namespace, bars: list[Bar], day: date) -> None:
    window = ScreeningWindow(bars, day)
    sessions = len(window.days)
    records = []
    selections: Counter[str] = Counter()
    strategies = STRATEGIES if args.strategy == "all" else (args.strategy,)
    for strategy in strategies:
        print(f"\n{STRATEGY_NAMES[strategy]} ({strategy})")
        candidates = window.rank(strategy, args.top)
        required = STRATEGY_LOOKBACK[strategy]
        if sessions < required:
            print(f"历史不足：需要 {required} 个交易日，目前有 {sessions} 个。")
        elif not candidates:
            print("该日没有股票满足该策略的历史覆盖和入选条件。")
        for rank, item in enumerate(candidates, 1):
            extra = ""
            if item.trend_6m is not None:
                extra = f"   跳月 6/12 月 {item.trend_6m:+.1%}/{item.trend_12m:+.1%}"
            if item.long_volatility is not None:
                extra += f"   一年波动 {item.long_volatility:.1%}"
            if item.ex_best_return is not None:
                extra += f"   剔除最强日后 {item.ex_best_return:+.1%}   上涨日占比 {item.up_day_share:.0%}"
            if strategy == "high52":
                extra += f"   收盘 / 252 日最高价 {item.high_52w_ratio:.1%}"
            elif strategy == "momentum_12_1":
                extra += f"   跳过近月的区间收益 {item.momentum_12_1:+.1%}"
            elif strategy == "low_breakout":
                extra += f"   前20日突破参考价 {item.breakout_level:.2f}   突破幅度 {item.breakout_margin:+.1%}"
            position = "—" if item.range_position is None else f"{item.range_position:.1%}"
            print(f"{rank:>2}. {item.symbol}   评分 {item.score:.1f}   "
                  f"252 日位置 {position}   距高点 {item.drawdown:.1%}   "
                  f"5 日 {item.rebound:+.1%}   20 日 {item.momentum:+.1%}   "
                  f"短期年化波动 {item.volatility:.1%}{extra}")
            selections[item.symbol] += 1
            records.append({"strategy": strategy, "rank": rank, **asdict(item)})
    if args.strategy == "all":
        overlaps = [f"{code}（{n} 组）" for code, n in selections.most_common() if n >= 2]
        print(f"\n各策略前 {args.top} 名中重复入选：" + ("、".join(overlaps) or "无"))
    if args.out:
        columns = ["strategy", "rank", *(field.name for field in fields(Candidate))]
        store_screen(args.out, columns, records, day=day, strategies=strategies, bars=bars)
        print(f"已保存 {len(records)} 条策略候选记录至 {args.out}")


def _evaluate(args: argparse.Namespace, bars: list[Bar]) -> None:
    strategies = STRATEGIES if args.strategy == "all" else (args.strategy,)
    anchor = max(STRATEGY_LOOKBACK[name] for name in strategies)
    print(f"预热 {anchor} 个交易日，持有 {args.horizon} 个交易日，单边成本 {args.cost_bps:g} 基点。")
    records = []
    for strategy in strategies:
        result = evaluate(bars, horizon=args.horizon, limit=args.top, cost_bps=args.cost_bps,
                          strategy=strategy, anchor_lookback=anchor)
        records.append({"strategy": strategy, "lookback_anchor": anchor, "top": args.top,
                        "horizon": args.horizon, "cost_bps": args.cost_bps, **asdict(result)})
        print(f"\n{STRATEGY_NAMES[strategy]} ({strategy})")
        print(f"完整信号期 {result.periods}，有候选 {result.active_periods} 期，"
              f"入选 {result.selected} 个样本，可测 {result.measured} 个，未能计量 {result.selected - result.measured} 个。")
        if not result.periods:
            print(f"至少需要 {anchor + args.horizon} 个交易日才能完成首期检验。")
        print(f"可测候选平均净收益 {_percent(result.mean_net_return)}，胜率 {_percent(result.win_rate)}。")
        print(f"按 {result.benchmark_periods} 个配对期等权，同期股票池平均净收益 {_percent(result.mean_benchmark_return)}，"
              f"候选平均超额 {_percent(result.mean_excess_return)}。")
    print("历史信号统计采用可观测的开收盘价，实际成交受涨跌停、流动性和交易成本影响。")
    if args.out:
        write_csv(args.out, list(records[0]), records)
        print(f"已保存策略比较至 {args.out}")


def _confirmed_screen(args, bars):
    from .company_data import load_company_data
    from .confirmation import price_ranks, selections
    from .diagnosis import market_sessions

    days, sessions, traded = market_sessions(bars)
    day = days[-1]
    window = sessions[-252:]
    ranked = price_ranks(window, day)
    if ranked:
        store = load_company_data(traded, [day], args.data_dir / "company-cache",
                                  filing_targets={(day, c.symbol) for c in ranked})
        picks, factors, _ = selections(window, day, store, args.top, ranked=ranked)
        included = set(picks["confirmed"])
        records = [{"strategy": "confirmed", "rank": i, **asdict(c), **factors[c.symbol]}
                   for i, c in enumerate((c for c in ranked if c.symbol in included), 1)]
        financial_known = sum(f["financial_pass"] is not None for f in factors.values())
    else:
        records, financial_known = [], 0
    print(f"截至 {day}，{len(ranked)} 只价格合格，{financial_known} 只有可核查财报，双确认选中 {len(records)} 只。")
    for r in records:
        print(f'{r["rank"]}. {r["symbol"]}　{r["industry"]}　同行超额 {r["industry_excess"]:+.1%}　'
              f'营收同比 {r["revenue_yoy"]:+.1%}　归母同比 {r["profit_yoy"]:+.1%}　报告期 {r["report_period"]}')
    if args.out:
        columns = ["strategy", "rank", *(field.name for field in fields(Candidate)), "industry", "industry_date",
                   "peer_count", "industry_excess", "industry_pass", "financial_pass", "financial_status",
                   "source", "filing_url", "report_period", "published", "available_date",
                   "revenue_yoy", "profit_yoy", "net_profit"]
        store_screen(args.out, columns, records, day=day, strategies=["confirmed"], bars=bars)


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "gate-study":
            from .gate_study import run_study
            output = args.out or args.data_dir / "gate-phases.csv"
            run_study(args.data_dir, output)
            print(f"已写入 {output}")
            return 0
        if args.command == "factor-study":
            from .factor_study import run_factor_study
            output = args.out or args.data_dir / "factor-validation.json"
            run_factor_study(args.data_dir, output)
            print(f"已写入 {output}")
            return 0
        if args.command == "export-dashboard":
            from .portable import export_dashboard
            if args.out.suffix.lower() != ".html":
                raise ValueError("请使用 .html 输出文件，避免写入行情或候选文件。")
            export_dashboard(args.data_dir, args.out)
            print(f"已导出离线看板 {args.out}")
            return 0
        if args.command == "dashboard":
            from .dashboard import serve
            if not 1 <= args.port <= 65535:
                raise ValueError("端口必须在 1 至 65535 之间")
            serve(args.data_dir, port=args.port, open_browser=args.open)
            return 0
        if args.command == "validate":
            from .holdout_data import prepare_holdouts
            from .validation import run_validation
            if args.fetch:
                prepare_holdouts(args.data_dir)
            run_validation(args.data_dir)
            return 0
        if args.command == "confirm-study":
            from .confirmation_sample import prepare_sample
            from .confirmation_study import run_confirmation
            if args.fetch:
                prepare_sample(args.data_dir)
            run_confirmation(args.data_dir)
            return 0
        if args.command == "fetch":
            end = args.end or _today()
            bars = _online(args, args.start, end)
            write_bars(args.out, bars)
            print(f"已保存 {len(bars)} 条后复权日线至 {args.out}，"
                  f"实际行情覆盖 {min(bar.date for bar in bars)} 至 {max(bar.date for bar in bars)}。")
            return 0
        if args.out and args.csv and args.csv.resolve() == args.out.resolve():
            raise ValueError("结果需要使用与输入行情不同的文件名")
        bars, source = _bars(args)
        if args.as_of:
            bars = [bar for bar in bars if bar.date <= args.as_of]
        if not bars:
            raise ValueError("所选日期范围内没有日线数据")
        latest = max(bar.date for bar in bars)
        symbols = len({bar.symbol for bar in bars})
        print(f"数据源 {source} | 行情截至 {latest} | 股票池 {symbols} 只")
        if args.as_of and latest < args.as_of:
            print(f"请求日期 {args.as_of}，使用最近可用行情 {latest}。")
        if args.command == "confirm-screen":
            _confirmed_screen(args, bars)
        elif args.command == "screen":
            _screen(args, bars, latest)
        else:
            _evaluate(args, bars)
    except (OSError, ValueError, PriceDataError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    return 0
