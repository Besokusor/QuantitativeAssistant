"""Replay price signals on the existing, fixed research cohorts."""

import argparse
import csv
import json
from bisect import bisect_left
from itertools import chain
from pathlib import Path
from statistics import median
from tempfile import NamedTemporaryFile

from .data import read_bars
from .diagnosis import market_sessions, path_marks
from .evaluation import _has_history, _net_return
from .factor_signals import FACTOR_NAMES, FactorHistory
from .holdout_data import N_STOCKS, PANELS, panel_symbols
from .signals import rank_candidates
from .validation import FEE, HORIZON, STUDY_WARMUP, TOP, mean_or_none, paired_interval


def _period(symbols, returns, hits, benchmark):
    net = [returns[s] for s in symbols if s in returns]
    paths = [hits[s] for s in symbols if s in hits]
    avg = mean_or_none(net)
    return {
        "selected": len(symbols), "net_measured": len(net), "measured": len(paths),
        "mean_net_return": avg, "continued_rate": mean_or_none(paths),
        "mean_excess_return": avg - benchmark if avg is not None and benchmark is not None else None,
    }


def study_panel(bars, panel, members, missing):
    if {b.symbol for b in bars} != members - missing or not missing <= members:
        raise ValueError(f"{panel.key} 的行情与冻结名单不符")
    if any(not panel.start <= bar.date <= panel.end for bar in bars):
        raise ValueError(f"{panel.key} 的行情超出冻结日期")
    days, sessions, traded = market_sessions(bars)
    start = max(STUDY_WARMUP - 1, bisect_left(days, panel.first_signal))
    if start >= len(days) - HORIZON:
        raise ValueError(f"{panel.key} 缺少可结算的完整观察期")
    history = FactorHistory(days, sessions)
    offsets = [[] for _ in range(HORIZON)]
    for index in range(start, len(days) - HORIZON):
        # Fix the rankings before reading forward labels. The historical control is
        # needed only on the original offset for paired comparisons to low breakout.
        picks = {key: [symbol for symbol, _ in history.ranks(index, key, TOP)] for key in FACTOR_NAMES}
        if (index - start) % HORIZON == 0:
            window = sessions[index - STUDY_WARMUP + 1:index + 1]
            control = rank_candidates(chain.from_iterable(s.values() for s in window), days[index],
                                      TOP, strategy="recovery")
            picks["recovery"] = [c.symbol for c in control]
        returns, hits = {}, {}
        for symbol in sessions[index]:
            if not _has_history(traded[symbol], index):
                continue
            net = _net_return(symbol, sessions, traded[symbol], index, HORIZON, FEE)
            if net is None:
                continue
            returns[symbol] = net
            hit = path_marks(symbol, sessions, index, FEE, net)[2]
            if hit is not None:
                hits[symbol] = hit
        benchmark = mean_or_none(returns.values())
        rows = {key: _period(symbols, returns, hits, benchmark) for key, symbols in picks.items()}
        offsets[(index - start) % HORIZON].append({
            "signal": str(days[index]), "exit": str(days[index + HORIZON]),
            "mean_pool_return": benchmark, "pool_hit_rate": mean_or_none(hits.values()), "strategies": rows,
        })
    strategies = []
    original = offsets[0]
    for key, name in FACTOR_NAMES.items():
        rows = [p["strategies"][key] for p in original]
        excess = [r["mean_excess_return"] for r in rows]
        phases = []
        for offset, observations in enumerate(offsets):
            values = [p["strategies"][key]["mean_excess_return"] for p in observations]
            phases.append({"offset": offset, "periods": len(values),
                           "paired_periods": sum(x is not None for x in values), "mean_excess_return": mean_or_none(values)})
        measured_phases = [p["mean_excess_return"] for p in phases if p["mean_excess_return"] is not None]
        lo, hi = paired_interval(excess)
        strategies.append({
            "strategy": key, "label": name, "periods": len(rows), "active_periods": sum(bool(r["selected"]) for r in rows),
            "selected": sum(r["selected"] for r in rows), "measured": sum(r["measured"] for r in rows),
            "net_measured": sum(r["net_measured"] for r in rows),
            "mean_net_return": mean_or_none(r["mean_net_return"] for r in rows),
            "continued_rate": mean_or_none(r["continued_rate"] for r in rows),
            "mean_excess_return": mean_or_none(excess), "ci_low": lo, "ci_high": hi,
            "paired_periods": sum(x is not None for x in excess),
            "mean_pool_return": mean_or_none(p["mean_pool_return"] for p, x in zip(original, excess) if x is not None),
            "pool_hit_rate": mean_or_none(p["pool_hit_rate"] for p, r in zip(original, rows) if r["measured"]),
            "phase_count": len(measured_phases), "positive_phases": sum(x > 0 for x in measured_phases),
            "phase_median": median(measured_phases) if measured_phases else None,
            "phase_min": min(measured_phases, default=None), "phase_max": max(measured_phases, default=None),
            "phases": phases,
        })
        if key == "low_breakout":
            comparison = {}
            for metric in ("mean_net_return", "continued_rate"):
                diffs = []
                for observation in original:
                    pair = observation["strategies"]
                    candidate, control = pair[key][metric], pair["recovery"][metric]
                    diffs.append(candidate - control if candidate is not None and control is not None else None)
                low, high = paired_interval(diffs)
                comparison[metric] = {"periods": sum(d is not None for d in diffs), "delta": mean_or_none(diffs),
                                      "ci_low": low, "ci_high": high}
            strategies[-1]["paired_recovery"] = comparison
    return {"id": panel.key, "label": panel.label, "universe_size": len(members),
            "missing_symbols": sorted(missing), "period_start": original[0]["signal"],
            "period_end": original[-1]["exit"], "strategies": strategies}


def run_factor_study(data_dir: Path, out: Path | None = None) -> dict:
    panels = []
    for panel in PANELS:
        folder = Path(data_dir) / "holdouts" / panel.key
        members = panel_symbols(folder)
        if len(members) != N_STOCKS:
            raise ValueError(f"{panel.key} 冻结样本应有 {N_STOCKS} 只")
        missing = set()
        if (folder / "missing.csv").is_file():
            with (folder / "missing.csv").open(encoding="utf-8-sig", newline="") as handle:
                missing = {r["symbol"] for r in csv.DictReader(handle)}
        panels.append(study_panel(read_bars(folder / "prices.csv"), panel, members, missing))
    result = {
        "schema_version": 1, "title": "价格因子与低位突破的历史复验", "horizon": HORIZON, "top": TOP,
        "cost_bps": FEE * 10000,
        "note": "两组沿用已研究的冻结股票池。原起点每20日选前十，次日开盘至第20日收盘，单边10基点。"
                "收益及超额按同日等权，区间采用连续三期区组重采样。20个起点共享行情，用于观察起点敏感性。"
                "这些历史结果仍需用新日期进行前瞻验证。",
        "panels": panels,
    }
    if out is not None:
        out = Path(out)
        out.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=out.parent, delete=False) as stream:
            tmp = Path(stream.name)
        try:
            tmp.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
            tmp.replace(out)
        finally:
            tmp.unlink(missing_ok=True)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="在两组冻结股票池上复验全池价格因子")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    target = args.out or args.data_dir / "factor-validation.json"
    run_factor_study(args.data_dir, target)
    print(f"价格因子复验已写入 {target}")
