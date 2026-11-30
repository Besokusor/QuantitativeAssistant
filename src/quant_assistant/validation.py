"""Evaluate the frozen selection rule once on each independent historical panel."""

import csv
import json
from bisect import bisect_left
from itertools import chain
from pathlib import Path
from random import Random
from statistics import fmean
from tempfile import NamedTemporaryFile

from .data import read_bars
from .diagnosis import market_sessions, path_marks
from .evaluation import _has_history, _net_return
from .holdout_data import N_STOCKS, PANELS, Panel, panel_symbols
from .signals import STRATEGY_NAMES, Bar, rank_candidates

TARGET = "次日开盘入场，第 5、10、20 日收盘均覆盖双边成本，且第 20 日收盘高于第 5 日。"
FEE = 0.001
HORIZON = 20
TOP = 10
STUDY_STRATEGIES = ("recovery", "trend", "defensive", "improved")
STUDY_WARMUP = 274


def mean_or_none(values):
    values = [value for value in values if value is not None]
    return fmean(values) if values else None


def paired_interval(differences: list[float | None]):
    """Resample consecutive signal periods together, including no-signal periods."""
    n = len(differences)
    measured = [v for v in differences if v is not None]
    if len(measured) < 3:
        return None, None
    generator = Random(71429)
    means = []
    for _ in range(4000):
        sample = []
        while len(sample) < n:
            start = generator.randrange(n)
            sample.extend(differences[(start + j) % n] for j in range(min(3, n - len(sample))))
        value = mean_or_none(sample)
        if value is not None:
            means.append(value)
    means.sort()
    return means[int(0.025 * (len(means) - 1))], means[int(0.975 * (len(means) - 1))]


def evaluate_panel(bars: list[Bar], panel: Panel, members: set[str], missing: set[str]) -> dict:
    # Enforce the declared sample boundary even if the caller supplies extra dates.
    bars = [b for b in bars if panel.start <= b.date <= panel.end]
    observed = {b.symbol for b in bars}
    if missing & observed or observed != members - missing or not missing <= members:
        raise ValueError(f"{panel.label} 行情与已选股票名单、缺失记录不一致")
    days, sessions, traded = market_sessions(bars)
    warmup = STUDY_WARMUP
    start = max(warmup - 1, bisect_left(days, panel.first_signal))
    periods = []
    for idx in range(start, len(days) - HORIZON, HORIZON):
        history = list(chain.from_iterable(s.values() for s in sessions[idx - warmup + 1:idx + 1]))
        # Select exclusively on today's visible price history, before evaluating outcomes.
        picks = {key: [c.symbol for c in rank_candidates(history, days[idx], TOP, strategy=key)]
                 for key in STUDY_STRATEGIES}
        returns, labels = {}, {}
        for code in sessions[idx]:
            if not _has_history(traded[code], idx):
                continue
            value = _net_return(code, sessions, traded[code], idx, HORIZON, FEE)
            if value is not None:
                returns[code] = value
                label = path_marks(code, sessions, idx, FEE, value)[2]
                if label is not None:
                    labels[code] = label
        benchmark = mean_or_none(returns.values())
        record = {"date": str(days[idx]), "entry": str(days[idx + 1]), "exit": str(days[idx + HORIZON]),
                  "benchmark_return": benchmark, "benchmark_hit": mean_or_none(labels.values()),
                  "benchmark_n": len(returns), "strategies": {}}
        for key, codes in picks.items():
            net = [returns[c] for c in codes if c in returns]
            hits = [labels[c] for c in codes if c in labels]
            record["strategies"][key] = {
                "symbols": codes, "selected": len(codes), "measured": len(hits), "net_measured": len(net),
                "continued_rate": mean_or_none(hits), "mean_net": mean_or_none(net),
                "excess": fmean(net) - benchmark if net else None,
            }
        periods.append(record)
    if not periods:
        raise ValueError(f"{panel.label} 没有完整的观测期")
    strategies = []
    for key in STUDY_STRATEGIES:
        rows = [p["strategies"][key] for p in periods]
        differences = []
        for period, row in zip(periods, rows):
            other = period["strategies"]["recovery"]["continued_rate"]
            rate = row["continued_rate"]
            differences.append(rate - other if rate is not None and other is not None else None)
        lo, hi = paired_interval(differences)
        strategies.append({
            "strategy": key, "label": STRATEGY_NAMES[key], "selected": sum(r["selected"] for r in rows),
            "active_periods": sum(r["selected"] > 0 for r in rows), "measured": sum(r["measured"] for r in rows),
            "measured_periods": sum(r["measured"] > 0 for r in rows),
            "net_measured": sum(r["net_measured"] for r in rows),
            "continued_rate": mean_or_none(r["continued_rate"] for r in rows),
            "benchmark_continued_rate": mean_or_none(p["benchmark_hit"] for p, r in zip(periods, rows) if r["measured"]),
            "mean_net_return": mean_or_none(r["mean_net"] for r in rows),
            "mean_excess_return": mean_or_none(r["excess"] for r in rows),
            "paired_periods": sum(d is not None for d in differences),
            "paired_rate": mean_or_none(r["continued_rate"] for r, d in zip(rows, differences) if d is not None),
            "paired_reference_rate": mean_or_none(p["strategies"]["recovery"]["continued_rate"]
                                                  for p, d in zip(periods, differences) if d is not None),
            "paired_delta": mean_or_none(differences), "ci_low": lo, "ci_high": hi,
        })
    return {
        "id": panel.key, "label": panel.label, "period_start": periods[0]["date"],
        "period_end": periods[-1]["exit"], "pool_date": str(panel.pool_date),
        "universe_size": len(members), "symbols_with_prices": len(observed), "missing_symbols": sorted(missing),
        "periods": len(periods), "strategies": strategies, "observations": periods,
    }


def run_validation(data_dir: Path) -> dict:
    panels = []
    for panel in PANELS:
        folder = data_dir / "holdouts" / panel.key
        members = panel_symbols(folder)
        if len(members) != N_STOCKS:
            raise ValueError(f"{panel.label} 与约定的 {N_STOCKS} 只股票不符")
        missing = set()
        if (folder / "missing.csv").exists():
            with (folder / "missing.csv").open(encoding="utf-8-sig", newline="") as handle:
                missing = {row["symbol"] for row in csv.DictReader(handle)}
        panels.append(evaluate_panel(read_bars(folder / "prices.csv"), panel, members, missing))
    new = [next(s for s in p["strategies"] if s["strategy"] == "improved") for p in panels]
    supported = all(s["paired_delta"] is not None and s["paired_delta"] > 0
                    and s["ci_low"] is not None and s["ci_low"] > 0 for s in new)
    result = {"title": "持续上涨样本外检验", "target_definition": TARGET, "panels": panels,
              "note": "两组数据均未用于调整参数。历史时段早于开发期，同期中证 500 检验股票池迁移。"
                      "命中率按信号日等权，差值只使用与低位反弹均有可测候选的日期。",
              "success_criterion_met": supported, "horizon": HORIZON, "top": TOP, "cost_bps": FEE * 10000,
              "verdict": "两组检验均支持命中率改善" if supported else "两组检验尚未共同证实命中率稳定改善"}
    output = data_dir / "validation.json"
    with NamedTemporaryFile(dir=data_dir, mode="w", encoding="utf-8", delete=False) as handle:
        path = Path(handle.name)
        json.dump(result, handle, ensure_ascii=False, indent=2, allow_nan=False)
    try:
        path.replace(output)
    finally:
        path.unlink(missing_ok=True)
    for p, s in zip(panels, new):
        diff = f'{s["paired_delta"]:+.2%}' if s["paired_delta"] is not None else "不可测"
        print(f'{p["label"]}，共 {p["periods"]} 期，新规则配对命中率差 {diff}')
    print(f'{result["verdict"]}。明细已写入 {output}')
    return result
