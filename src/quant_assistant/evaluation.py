"""Non-overlapping, close-signal event study on a single observed market calendar."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from itertools import chain
from math import isfinite
from statistics import fmean

from .signals import LOOKBACK, MIN_TRADED_SESSIONS, STRATEGY_LOOKBACK, Bar, rank_candidates


@dataclass(frozen=True, slots=True)
class Evaluation:
    periods: int
    active_periods: int
    selected: int
    measured: int
    mean_net_return: float | None
    win_rate: float | None
    benchmark_periods: int
    mean_benchmark_return: float | None
    mean_excess_return: float | None


def _has_history(trading_days: list[int], signal: int) -> bool:
    """Apply the screen's history-coverage requirements to the comparison universe."""
    end = bisect_right(trading_days, signal)
    start = bisect_left(trading_days, signal - LOOKBACK + 1, 0, end)
    recent_start = bisect_left(trading_days, signal - 20, start, end)
    return end - start >= MIN_TRADED_SESSIONS and end - recent_start == 21


def _valid_quote(bar: Bar | None) -> bool:
    return (
        bar is not None and isfinite(bar.volume) and bar.volume > 0
        and all(isfinite(x) for x in (bar.open, bar.high, bar.low, bar.close))
        and 0 < bar.low <= bar.open <= bar.high and bar.low <= bar.close <= bar.high
    )


def _net_return(
    symbol: str, sessions: list[dict[str, Bar]], trading_days: list[int],
    signal: int, horizon: int, fee: float,
) -> float | None:
    entry = sessions[signal + 1].get(symbol)
    exit_index = signal + horizon
    exit_bar = sessions[exit_index].get(symbol)
    if not _valid_quote(entry) or not _valid_quote(exit_bar):
        return None
    # Daily bars have no order book or price-limit fields. Exclude one-price
    # upward entries and downward exits as conservative proxies for locked days.
    if entry.high == entry.low and entry.open > sessions[signal][symbol].close:
        return None
    if exit_bar.high == exit_bar.low:
        previous = trading_days[bisect_left(trading_days, exit_index) - 1]
        if exit_bar.close < sessions[previous][symbol].close:
            return None
    return (exit_bar.close / entry.open) * ((1 - fee) / (1 + fee)) - 1


def evaluate(
    bars: Sequence[Bar], *, horizon: int = 20, limit: int = 10, cost_bps: float = 10.0,
    strategy: str = "recovery", anchor_lookback: int | None = None,
) -> Evaluation:
    """Measure next-open to Nth-session-close returns, using a fee on each side.

    Set anchor_lookback to the largest warm-up when comparing strategies on
    identical signal dates. Each strategy still receives its own price window.
    Mean return and win rate weight measured selections equally. Benchmark and
    excess returns weight paired signal dates equally. The benchmark shares the
    basic trailing-year coverage and execution rules across all strategies. Missing or
    halted endpoint bars and directionally blocked one-price bars are unmeasured,
    never rolled forward or imputed. Results condition on observable exits;
    a delisting or long halt can therefore bias comparisons. This event study
    does not simulate a tradable equity curve.
    """
    if horizon < 2:
        raise ValueError("A 股采用 T+1 交易，持有期至少为 2 个交易日")
    if limit < 1:
        raise ValueError("入选数量必须为正整数")
    if not isfinite(cost_bps) or not 0 <= cost_bps < 10_000:
        raise ValueError("单边交易成本须为 0 至 10000 之间的有限基点数（不含 10000）")
    if strategy not in STRATEGY_LOOKBACK:
        raise ValueError(f"未识别的策略 {strategy!r}，可选策略为 {', '.join(STRATEGY_LOOKBACK)}")
    lookback = STRATEGY_LOOKBACK[strategy]
    if anchor_lookback is None:
        anchor_lookback = lookback
    if anchor_lookback < lookback:
        raise ValueError(f"{strategy} 的首次信号至少需要 {lookback} 个交易日")
    fee = cost_bps / 10_000
    by_date: dict[date, dict[str, Bar]] = {}
    for bar in bars:
        session = by_date.setdefault(bar.date, {})
        if bar.symbol in session:
            raise ValueError(f"Duplicate quote for {bar.symbol} on {bar.date}")
        session[bar.symbol] = bar

    days = sorted(by_date)
    sessions = [by_date[day] for day in days]
    traded: dict[str, list[int]] = defaultdict(list)
    for index, session in enumerate(sessions):
        for symbol, bar in session.items():
            if isfinite(bar.close) and bar.close > 0 and isfinite(bar.volume) and bar.volume > 0:
                traded[symbol].append(index)

    signal_indices = range(anchor_lookback - 1, len(days) - horizon, horizon)
    active_periods = selected = 0
    observations: list[float] = []
    benchmarks: list[float] = []
    excess_returns: list[float] = []
    for signal in signal_indices:
        window = sessions[signal - lookback + 1:signal + 1]
        history = chain.from_iterable(session.values() for session in window)
        candidates = rank_candidates(history, as_of=days[signal], limit=limit, strategy=strategy)
        if not candidates:
            continue
        active_periods += 1
        selected += len(candidates)
        measured: dict[str, float] = {}
        for symbol in sessions[signal]:
            trading_days = traded[symbol]
            if _has_history(trading_days, signal):
                value = _net_return(symbol, sessions, trading_days, signal, horizon, fee)
                if value is not None:
                    measured[symbol] = value
        picks = [measured[c.symbol] for c in candidates if c.symbol in measured]
        if picks:
            benchmark = fmean(measured.values())
            observations.extend(picks)
            benchmarks.append(benchmark)
            excess_returns.append(fmean(picks) - benchmark)

    return Evaluation(
        periods=len(signal_indices), active_periods=active_periods, selected=selected,
        measured=len(observations), mean_net_return=fmean(observations) if observations else None,
        win_rate=fmean(r > 0 for r in observations) if observations else None,
        benchmark_periods=len(benchmarks), mean_benchmark_return=fmean(benchmarks) if benchmarks else None,
        mean_excess_return=fmean(excess_returns) if excess_returns else None,
    )
