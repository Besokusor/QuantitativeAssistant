"""Cross-sectional price ranks, built from dated adjusted quotes and trading-day coverage."""

from __future__ import annotations

from dataclasses import dataclass
from itertools import accumulate
from math import isfinite, sqrt
from statistics import stdev
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import date

    from .signals import Bar, Candidate


FACTOR_LOOKBACK = {"high52": 252, "momentum_12_1": 253, "low_breakout": 252}
FACTOR_NAMES = {"high52": "52周高点强度", "momentum_12_1": "跳月截面动量", "low_breakout": "低位首次突破"}


@dataclass
class _Prices:
    closes: list[float | None]
    highs: list[float]
    traded_count: list[int]

    def previous_ceiling(self, index: int) -> float:
        return max(self.highs[index - 20:index])

    def low_breakout(self, index: int, low_gate: str) -> float | None:
        from .signals import LOW_GATES

        # The previous day's breakout test needs its own 20 earlier sessions.
        if self.traded_count[index + 1] - self.traded_count[index - 21] != 22:
            return None
        close = self.closes[index]
        if close <= self.previous_ceiling(index) or self.closes[index - 1] > self.previous_ceiling(index - 1):
            return None
        year = [c for c in self.closes[index - 251:index + 1] if c is not None]
        floor, peak = min(year), max(year)
        if peak == floor:
            return None
        position = (close - floor) / (peak - floor)
        thresholds = LOW_GATES[low_gate]
        if thresholds is not None and (position > thresholds[0] or close > thresholds[1] * peak):
            return None
        return 1 - position


class FactorHistory:
    """Share the same point-in-time ranking between daily screens and all study offsets."""

    def __init__(self, days: list[date], sessions: list[dict[str, Bar]]):
        self.days = days
        self.stocks = {}
        symbols = set().union(*(s.keys() for s in sessions))
        for symbol in symbols:
            closes, highs = [], []
            for session in sessions:
                bar = session.get(symbol)
                if (bar is not None and isfinite(bar.volume) and bar.volume > 0
                        and isfinite(bar.high) and 0 < bar.close <= bar.high):
                    closes.append(bar.close)
                    highs.append(bar.high)
                else:
                    closes.append(None)
                    highs.append(0.0)
            counts = list(accumulate((int(c is not None) for c in closes), initial=0))
            self.stocks[symbol] = _Prices(closes, highs, counts)

    def ranks(self, index: int, strategy: str, limit: int, low_gate: str = "original") -> list[tuple[str, float]]:
        required = FACTOR_LOOKBACK[strategy]
        if index + 1 < required:
            return []
        days = self.days[index + 1 - required:index + 1]
        if (days[-1] - days[0]).days > round(410 * required / 252) or any(
            (right - left).days > 21 for left, right in zip(days, days[1:])
        ):
            return []
        ranks = []
        for symbol, stock in self.stocks.items():
            counts = stock.traded_count
            if counts[index + 1] - counts[index - 251] < 240 or counts[index + 1] - counts[index - 20] != 21:
                continue
            if strategy == "high52":
                peak = max(stock.highs[index - 251:index + 1])
                value = stock.closes[index] / peak
            elif strategy == "momentum_12_1":
                start, end = stock.closes[index - 252], stock.closes[index - 21]
                if start is None or end is None:
                    continue
                value = end / start - 1
            else:
                value = stock.low_breakout(index, low_gate)
                if value is None:
                    continue
            ranks.append((symbol, value))
        ranks.sort(key=lambda pair: (-pair[1], pair[0]))
        return ranks[:limit]

    def candidates(self, index: int, strategy: str, limit: int, low_gate: str = "original") -> list[Candidate]:
        from .signals import Candidate

        candidates = []
        for symbol, value in self.ranks(index, strategy, limit, low_gate):
            stock = self.stocks[symbol]
            closes = stock.closes
            year = [c for c in closes[index - 251:index + 1] if c is not None]
            recent = closes[index - 20:index + 1]
            last, floor, peak = recent[-1], min(year), max(year)
            daily = [b / a - 1 for a, b in zip(recent, recent[1:])]
            level = stock.previous_ceiling(index) if strategy == "low_breakout" else None
            candidates.append(Candidate(
                symbol=symbol, date=self.days[index], score=100 * value,
                range_position=(last - floor) / (peak - floor) if peak > floor else None,
                drawdown=last / peak - 1, rebound=last / recent[-6] - 1, momentum=last / recent[0] - 1,
                volatility=stdev(daily) * sqrt(252),
                high_52w_ratio=value if strategy == "high52" else None,
                momentum_12_1=value if strategy == "momentum_12_1" else None,
                breakout_level=level, breakout_margin=last / level - 1 if level is not None else None,
            ))
        return candidates
