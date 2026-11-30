"""Explain the original three screens by tracing returns through nested stock pools."""

import argparse
import json
from collections import Counter, defaultdict
from datetime import date
from itertools import chain
from math import ceil, isfinite
from pathlib import Path
from statistics import fmean, median

from .data import read_bars
from .evaluation import _has_history, _net_return, _valid_quote
from .signals import LOOKBACK, Bar, rank_candidates


ORIGINAL_STRATEGIES = ("recovery", "trend", "defensive")
HORIZON = 20
WARMUP = 274


def _mean(values):
    values = [v for v in values if v is not None]
    return fmean(values) if values else None


def _low_at_signal(symbol, window):
    closes = [bar.close for session in window[-LOOKBACK:]
              if (bar := session.get(symbol)) is not None and _valid_quote(bar)]
    last = closes[-1]
    floor, peak = min(closes), max(closes)
    return peak > floor and (last - floor) / (peak - floor) <= 0.45 and last <= 0.9 * peak


def path_marks(symbol, sessions, signal, fee, net20):
    """Mark days 5/10 and sustained success after validating entry and day-20 exit.

    Supply the nonmissing net20 from evaluation._net_return with horizon=20 and
    the same one-way fee (fraction). Day 5 and day 10 are marked closes, not exits.
    """
    entry = sessions[signal + 1][symbol].open
    fee_multiplier = (1 - fee) / (1 + fee)
    marks = []
    for step in (5, 10):
        bar = sessions[signal + step].get(symbol)
        marks.append((bar.close / entry) * fee_multiplier - 1 if _valid_quote(bar) else None)
    net5, net10 = marks
    sustained = None if None in (net5, net10) else min(net5, net10, net20) > 0 and net20 > net5
    return net5, net10, sustained


def _summary(periods, events, fee, limit):
    active = [p for p in periods if p["excess"] is not None]
    measured = [e for e in events if e["net20"] is not None]
    returns = sorted(e["net20"] for e in measured)
    excess = [p["excess"] for p in active]
    symbols = Counter(e["symbol"] for e in events)
    positive5 = [e for e in measured if e["net5"] is not None and e["net5"] > 0]
    tail = max(1, ceil(len(returns) / 10))
    worst = min(active, key=lambda p: p["excess"]) if active else None
    best = max(active, key=lambda p: p["excess"]) if active else None
    return {
        "periods": len(periods), "active_periods": len(active),
        "selected": len(events), "measured": len(measured), "unique_symbols": len(symbols),
        "top5_selection_share": sum(n for _, n in symbols.most_common(5)) / len(events) if events else None,
        "mean_picks_per_active_period": _mean(p["selected"] for p in active),
        "periods_without_rank_truncation": sum(p["eligible_count"] <= limit for p in active),
        "mean_net": _mean(returns), "median_net": median(returns) if returns else None,
        "win_rate": _mean(r > 0 for r in returns),
        "bottom_decile_mean": _mean(returns[:tail]), "top_decile_mean": _mean(returns[-tail:]),
        "day5_winners_observed20": len(positive5),
        "day5_winners_nonpositive20": sum(e["net20"] <= 0 for e in positive5),
        "period_win_rate": _mean(x > 0 for x in excess),
        "period_mean_net": _mean(p["selected_return"] for p in active),
        "mean_benchmark": _mean(p["benchmark_return"] for p in active),
        "sustained_measured": sum(e["sustained"] is not None for e in measured),
        "sustained_hit_rate": _mean(p["sustained_hit_rate"] for p in active),
        "paired_sustained_benchmark_rate": _mean(
            p["sustained_benchmark_rate"] for p in active if p["sustained_hit_rate"] is not None
        ),
        "mean_excess": _mean(excess),
        "gross_excess": _mean(x * (1 + fee) / (1 - fee) for x in excess),
        "low_minus_benchmark": _mean(p["low_minus_benchmark"] for p in active),
        "gate_minus_low": _mean(p["gate_minus_low"] for p in active),
        "ranking_increment": _mean(p["ranking_increment"] for p in active),
        "mean_excess_market_up": _mean(p["excess"] for p in active if p["benchmark_return"] > 0),
        "mean_excess_market_flat_or_down": _mean(p["excess"] for p in active if p["benchmark_return"] <= 0),
        "up_market_periods": sum(p["benchmark_return"] > 0 for p in active),
        "worst_signal": worst["signal_date"] if worst else None,
        "worst_excess": worst["excess"] if worst else None,
        "best_signal": best["signal_date"] if best else None,
        "best_excess": best["excess"] if best else None,
    }


def _findings(strategies, limit):
    recovery, trend, defensive = (strategies[k]["summary"] for k in ORIGINAL_STRATEGIES)
    if not all(s["active_periods"] for s in (recovery, trend, defensive)):
        return []
    notes = [
        {"title": "低位股票与同期全池的差距",
         "detail": f"在反弹策略有信号的 {recovery['active_periods']} 期，只按低位门槛选股的平均超额为"
                   f" {100 * recovery['low_minus_benchmark']:+.2f} 个百分点，"
                   f"最终前 {limit} 名的平均超额为 {100 * recovery['mean_excess']:+.2f} 个百分点。"},
        {"title": "一年低波动排序的影响",
         "detail": f"在同样满足防御策略入选条件的股票中，按波动率选出的前 {limit} 名，相对全部合格股票的"
                   f"平均收益差为 {100 * defensive['ranking_increment']:+.2f} 个百分点。"},
        {"title": "中期趋势策略的候选宽度",
         "detail": f"中期趋势策略平均每期选中 {trend['mean_picks_per_active_period']:.1f} 只。"
                   f"{trend['active_periods']} 个有候选期中，{trend['periods_without_rank_truncation']} 期"
                   f"通过条件的股票不超过 {limit} 只，排名阶段保留了全部合格股票。"},
    ]
    if recovery["sustained_hit_rate"] is not None:
        notes.append({"title": "短期回升的延续情况",
                      "detail": f"按信号日等权，低位反弹候选的持续上涨命中率为"
                                f" {recovery['sustained_hit_rate']:.1%}，同期可测股票池为"
                                f" {recovery['paired_sustained_benchmark_rate']:.1%}。"})
    return notes


def market_sessions(bars: list[Bar]) -> tuple[list[date], list[dict[str, Bar]], dict[str, list[int]]]:
    """Group bars by market date and index each symbol's valid trading sessions."""
    by_date: dict[date, dict[str, Bar]] = defaultdict(dict)
    for bar in bars:
        if bar.symbol in by_date[bar.date]:
            raise ValueError(f"{bar.date} {bar.symbol} 存在重复行情")
        by_date[bar.date][bar.symbol] = bar
    days = sorted(by_date)
    sessions = [by_date[day] for day in days]
    traded = defaultdict(list)
    for index, session in enumerate(sessions):
        for symbol, bar in session.items():
            if _valid_quote(bar):
                traded[symbol].append(index)
    return days, sessions, traded


def diagnose(bars: list[Bar], *, limit: int = 10, cost_bps: float = 10.0):
    """Replay the 20-session study. Each stage shares endpoint and fee rules."""
    if limit < 1 or not isfinite(cost_bps) or not 0 <= cost_bps < 10_000:
        raise ValueError("候选数量或单边成本无效")
    fee = cost_bps / 10_000
    days, sessions, traded = market_sessions(bars)
    periods = {key: [] for key in ORIGINAL_STRATEGIES}
    events = {key: [] for key in ORIGINAL_STRATEGIES}
    for signal in range(WARMUP - 1, len(days) - HORIZON, HORIZON):
        window = sessions[signal - WARMUP + 1:signal + 1]
        history = list(chain.from_iterable(row.values() for row in window))
        returns = {}
        for symbol in sessions[signal]:
            indices = traded[symbol]
            if _has_history(indices, signal):
                value = _net_return(symbol, sessions, indices, signal, HORIZON, fee)
                if value is not None:
                    returns[symbol] = value
        low_returns = [r for symbol, r in returns.items() if _low_at_signal(symbol, window)]
        benchmark, low = _mean(returns.values()), _mean(low_returns)
        marks = {s: path_marks(s, sessions, signal, fee, r) for s, r in returns.items()}
        sustained_benchmark = _mean(path[2] for path in marks.values())
        for key in ORIGINAL_STRATEGIES:
            ranked = rank_candidates(history, days[signal], len(sessions[signal]), strategy=key)
            picks = ranked[:limit]
            gate = _mean(returns.get(c.symbol) for c in ranked)
            selected = _mean(returns.get(c.symbol) for c in picks)
            paired = selected is not None
            row = {
                "signal_date": str(days[signal]), "entry_date": str(days[signal + 1]),
                "exit_date": str(days[signal + HORIZON]),
                "benchmark_count": len(returns), "low_count": len(low_returns),
                "eligible_count": len(ranked), "selected": len(picks),
                "measured": sum(c.symbol in returns for c in picks),
                "benchmark_return": benchmark, "low_return": low,
                "eligible_return": gate, "selected_return": selected,
                "sustained_hit_rate": _mean(marks[c.symbol][2] for c in picks if c.symbol in marks),
                "sustained_benchmark_rate": sustained_benchmark,
                "excess": selected - benchmark if paired else None,
                "low_minus_benchmark": low - benchmark if paired else None,
                "gate_minus_low": gate - low if paired else None,
                "ranking_increment": selected - gate if paired else None,
            }
            periods[key].append(row)
            for rank, c in enumerate(picks, 1):
                net5, net10, sustained = marks.get(c.symbol, (None, None, None))
                events[key].append({
                    "signal_date": str(days[signal]), "symbol": c.symbol, "rank": rank,
                    "score": c.score, "range_position": c.range_position, "drawdown": c.drawdown,
                    "signal_momentum5": c.rebound, "signal_momentum20": c.momentum,
                    "net5": net5, "net10": net10, "net20": returns.get(c.symbol), "sustained": sustained,
                })
    strategies = {key: {"summary": _summary(periods[key], events[key], fee, limit),
                        "periods": periods[key], "events": events[key]} for key in ORIGINAL_STRATEGIES}
    return {
        "warmup": WARMUP, "horizon": HORIZON, "top": limit, "cost_bps": cost_bps,
        "first_bar": str(days[0]) if days else None, "last_bar": str(days[-1]) if days else None,
        "strategies": strategies,
        "findings": _findings(strategies, limit),
    }


def main():
    parser = argparse.ArgumentParser(description="分解原三套低位筛选策略的历史收益差")
    parser.add_argument("--csv", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    if args.csv.resolve() == args.out.resolve():
        parser.error("诊断输出须使用独立文件")
    result = diagnose(read_bars(args.csv))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False),
                        encoding="utf-8")


if __name__ == "__main__":
    main()
