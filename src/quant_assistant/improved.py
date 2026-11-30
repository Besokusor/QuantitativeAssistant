"""Price-path measurements for the low-position recovery screen."""

from collections.abc import Sequence
from dataclasses import dataclass
from math import expm1, fsum, isfinite, log


@dataclass(frozen=True, slots=True)
class PersistenceFactors:
    score: float
    up_day_share: float
    ex_best_return: float
    path_efficiency: float
    first_10d: float
    last_10d: float


def score_persistence(recent_closes: Sequence[float]) -> PersistenceFactors | None:
    """Score 21 consecutive traded closes, ordered oldest to newest."""
    if len(recent_closes) != 21 or not all(isfinite(c) and c > 0 for c in recent_closes):
        return None
    first, middle, last = recent_closes[0], recent_closes[10], recent_closes[20]
    if not first < middle < last:
        return None

    log_prices = [log(close) for close in recent_closes]
    daily = [current - prior for prior, current in zip(log_prices, log_prices[1:])]
    up_day_share = sum(current > prior for prior, current in zip(recent_closes, recent_closes[1:])) / 20
    daily.remove(max(daily))  # Even when maxima tie, remove exactly one day.
    net_move = fsum(daily)
    if net_move <= 0:
        return None
    path_efficiency = net_move / fsum(abs(change) for change in daily)
    return PersistenceFactors(
        score=50 * (up_day_share + path_efficiency),
        up_day_share=up_day_share,
        ex_best_return=expm1(net_move),
        path_efficiency=path_efficiency,
        first_10d=middle / first - 1,
        last_10d=last / middle - 1,
    )
