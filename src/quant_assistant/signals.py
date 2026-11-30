"""Daily low-price-position and recovery screen for a single market calendar."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from math import isfinite, sqrt
from statistics import fmean, stdev

from .factor_signals import FACTOR_LOOKBACK, FACTOR_NAMES, FactorHistory
from .improved import score_persistence


LOOKBACK = 252
MIN_TRADED_SESSIONS = 240
LOW_GATES = {"original": (0.45, 0.90), "relaxed": (0.65, 0.95), "none": None}
STRATEGY_LOOKBACK = {"recovery": LOOKBACK, "trend": 274, "defensive": LOOKBACK + 1,
                     "improved": LOOKBACK, **FACTOR_LOOKBACK}
STRATEGIES = tuple(STRATEGY_LOOKBACK)
STRATEGY_NAMES = {"recovery": "低位反弹", "trend": "中期趋势回调", "defensive": "低波动回升",
                  "improved": "连续回升", **FACTOR_NAMES}


@dataclass(frozen=True, slots=True)
class Bar:
    date: date
    symbol: str
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass(frozen=True, slots=True)
class Candidate:
    symbol: str
    date: date
    score: float
    range_position: float | None
    drawdown: float
    rebound: float
    momentum: float
    volatility: float
    trend_6m: float | None = None
    trend_12m: float | None = None
    long_volatility: float | None = None
    up_day_share: float | None = None
    ex_best_return: float | None = None
    path_efficiency: float | None = None
    first_10d: float | None = None
    last_10d: float | None = None
    high_52w_ratio: float | None = None
    momentum_12_1: float | None = None
    breakout_level: float | None = None
    breakout_margin: float | None = None


def _long_volatility(window: list[float | None]) -> float | None:
    # 253 calendar-aligned closes yield up to 252 single-session returns.
    returns = [
        today / yesterday - 1
        for yesterday, today in zip(window, window[1:])
        if yesterday is not None and today is not None
    ]
    return stdev(returns) * sqrt(252) if len(returns) >= 230 else None


def _candidate(symbol: str, signal_date: date, window: list[float | None], strategy: str,
               low_gate: str = "original") -> Candidate | None:
    # Keep the calendar alignment. A missing recent quote must not shorten a return horizon.
    recent = [value for value in window[-21:] if value is not None]
    if len(recent) != 21:
        return None
    traded = [value for value in window[-LOOKBACK:] if value is not None]
    if len(traded) < MIN_TRADED_SESSIONS:
        return None

    last = recent[-1]
    floor, peak = min(traded), max(traded)
    if peak == floor:
        return None
    range_position = (last - floor) / (peak - floor)
    drawdown = last / peak - 1
    rebound = last / recent[-6] - 1
    momentum = last / recent[0] - 1
    thresholds = LOW_GATES[low_gate]
    if thresholds is not None and (range_position > thresholds[0] or last > thresholds[1] * peak):
        return None
    if last <= fmean(recent[-20:]):
        return None

    returns = [today / yesterday - 1 for yesterday, today in zip(recent, recent[1:])]
    volatility = stdev(returns) * sqrt(252)
    if strategy == "improved":
        factors = score_persistence(recent)
        if factors is None:
            return None
        return Candidate(symbol, signal_date, factors.score, range_position, drawdown, rebound,
                         momentum, volatility, up_day_share=factors.up_day_share,
                         ex_best_return=factors.ex_best_return, path_efficiency=factors.path_efficiency,
                         first_10d=factors.first_10d, last_10d=factors.last_10d)
    trend_6m = trend_12m = long_volatility = None
    if strategy == "recovery":
        if rebound <= 0 or momentum <= 0:
            return None
        score = (
            40 * (1 - range_position)
            + 20 * min(rebound / 0.08, 1)
            + 25 * min(momentum / 0.15, 1)
            + 15 * max(1 - volatility / 0.50, 0)
        )
    else:
        long_volatility = _long_volatility(window[-253:])
        if long_volatility is None:
            return None
        if strategy == "trend":
            year_start, half_year_start, end = window[-274], window[-148], window[-22]
            if rebound <= 0 or year_start is None or half_year_start is None or end is None:
                return None
            trend_6m = end / half_year_start - 1
            trend_12m = end / year_start - 1
            risk_adjusted = (trend_6m + trend_12m) / (2 * max(long_volatility, 0.05))
            if risk_adjusted <= 0:
                return None
            score = 100 * risk_adjusted / (1 + risk_adjusted)
        else:  # defensive
            if momentum <= 0:
                return None
            score = 100 / (1 + long_volatility)
    return Candidate(symbol, signal_date, score, range_position, drawdown, rebound, momentum,
                     volatility, trend_6m, trend_12m, long_volatility)


def rank_candidates(
    bars: Iterable[Bar], as_of: date, limit: int = 10, *, strategy: str = "recovery",
    low_gate: str = "original",
) -> list[Candidate]:
    """Rank after the latest supplied session on or before as_of, using adjusted prices.

    Observed dates across the universe form the shared market calendar. A symbol
    needs a traded close on each of the final 21 sessions. Scores are heuristic
    points, and all return and volatility fields are decimal fractions. For the
    four low-position screens, low_gate controls only their two price-location gates.
    """
    if limit < 1:
        raise ValueError("limit must be positive")
    if low_gate not in LOW_GATES:
        raise ValueError(f"未知低位门槛 {low_gate!r}")
    if strategy not in STRATEGIES:
        raise ValueError(f"未识别的策略 {strategy!r}，可选策略为 {', '.join(STRATEGIES)}")
    by_date: dict[date, dict[str, Bar]] = {}
    for bar in bars:
        if bar.date > as_of:
            continue
        session = by_date.setdefault(bar.date, {})
        if bar.symbol in session:
            raise ValueError(f"Duplicate quote for {bar.symbol} on {bar.date}")
        session[bar.symbol] = bar

    required = STRATEGY_LOOKBACK[strategy]
    dates = sorted(by_date)[-required:]
    if len(dates) < required:
        return []
    if strategy in FACTOR_LOOKBACK:
        return FactorHistory(dates, [by_date[d] for d in dates]).candidates(len(dates) - 1, strategy, limit, low_gate)
    # Sparse weekly/monthly inputs must not be mistaken for a one-year daily series.
    if (dates[-1] - dates[0]).days > round(410 * required / LOOKBACK) or any(
        (right - left).days > 21 for left, right in zip(dates, dates[1:])
    ):
        return []
    sessions = [{symbol: bar.close if isfinite(bar.volume) and bar.volume > 0 and
                 isfinite(bar.close) and bar.close > 0 else None
                 for symbol, bar in by_date[day].items()} for day in dates]
    candidates = []
    for symbol, latest in sessions[-1].items():
        if latest is None:
            continue
        candidate = _candidate(symbol, dates[-1], [session.get(symbol) for session in sessions],
                               strategy, low_gate)
        if candidate is not None:
            candidates.append(candidate)
    candidates.sort(key=lambda candidate: (-candidate.score, candidate.symbol))
    return candidates[:limit]
