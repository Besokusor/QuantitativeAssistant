"""Replay pre-existing holdout panels across low-gate choices and calendar offsets."""

import argparse
import csv
from bisect import bisect_left
from collections import defaultdict
from itertools import chain
from pathlib import Path
from statistics import fmean

from .data import read_bars, write_csv
from .diagnosis import market_sessions, path_marks
from .evaluation import _has_history, _net_return
from .holdout_data import N_STOCKS, PANELS, panel_symbols
from .signals import LOOKBACK, LOW_GATES, rank_candidates
from .validation import FEE, HORIZON, STUDY_WARMUP, TOP, mean_or_none


STRATEGIES = ("recovery", "improved")


def _outcomes(sessions, traded, signal):
    returns, hits = {}, {}
    for symbol in sessions[signal]:
        if not _has_history(traded[symbol], signal):
            continue
        net = _net_return(symbol, sessions, traded[symbol], signal, HORIZON, FEE)
        if net is None:
            continue
        returns[symbol] = net
        label = path_marks(symbol, sessions, signal, FEE, net)[2]
        if label is not None:
            hits[symbol] = label
    return returns, hits


def _period(eligible, returns, hits):
    picks = eligible[:TOP]
    net = [returns[c.symbol] for c in picks if c.symbol in returns]
    marked = [hits[c.symbol] for c in picks if c.symbol in hits]
    return {
        "eligible": len(eligible), "selected": len(picks),
        "net_measured": len(net), "hit_measured": len(marked),
        "mean_net": mean_or_none(net), "hit_rate": mean_or_none(marked),
        "excess": fmean(net) - fmean(returns.values()) if net else None,
        "hit_excess": fmean(marked) - fmean(hits.values()) if marked else None,
    }


def _phase_summary(rows, original):
    # Both vectors retain every scheduled signal, including empty signals.
    out = {"periods": len(rows), "active": sum(r["selected"] > 0 for r in rows)}
    for key in ("eligible", "selected", "net_measured", "hit_measured"):
        out[key] = sum(r[key] for r in rows)
    for key in ("mean_net", "excess", "hit_rate", "hit_excess"):
        out[key] = mean_or_none(r[key] for r in rows)
    for metric, prefix in (("mean_net", "net"), ("hit_rate", "hit")):
        out[f"{prefix}_periods"] = sum(r[metric] is not None for r in rows)
        deltas = [r[metric] - base[metric] for r, base in zip(rows, original)
                  if r[metric] is not None and base[metric] is not None]
        out[f"paired_{prefix}_periods"] = len(deltas)
        out[f"paired_{prefix}_delta"] = mean_or_none(deltas)
    return out


def study_panel(panel, bars, members, missing):
    if any(b.date < panel.start or b.date > panel.end for b in bars):
        raise ValueError(f"{panel.label} 行情日期超出冻结区间")
    if not missing <= members or {b.symbol for b in bars} != members - missing:
        raise ValueError(f"{panel.label} 行情、成员与缺失记录不一致")
    days, sessions, traded = market_sessions(bars)
    first = max(STUDY_WARMUP - 1, bisect_left(days, panel.first_signal))
    rows = []
    for offset in range(HORIZON):
        indices = range(first + offset, len(days) - HORIZON, HORIZON)
        if not indices:
            raise ValueError(f"{panel.label} 缺少起算偏移 {offset} 的完整持有期")
        periods = defaultdict(list)
        for signal in indices:
            past = sessions[signal - LOOKBACK + 1:signal + 1]
            history = list(chain.from_iterable(s.values() for s in past))
            # Rank the full pool before taking TOP to measure the qualifying breadth.
            ranks = {(strategy, gate): rank_candidates(
                history, days[signal], len(sessions[signal]), strategy=strategy, low_gate=gate)
                for strategy in STRATEGIES for gate in LOW_GATES}
            returns, hits = _outcomes(sessions, traded, signal)
            for key, eligible in ranks.items():
                periods[key].append(_period(eligible, returns, hits))
        for (strategy, gate), variant in periods.items():
            rows.append({
                "panel": panel.key, "strategy": strategy, "gate": gate, "offset": offset,
                "first_signal": days[indices[0]].isoformat(),
                "last_exit": days[indices[-1] + HORIZON].isoformat(),
                **_phase_summary(variant, periods[strategy, "original"]),
            })
    return rows


def run_study(data_dir, output):
    rows = []
    for panel in PANELS:
        folder = data_dir / "holdouts" / panel.key
        members = panel_symbols(folder)
        if len(members) != N_STOCKS:
            raise ValueError(f"{panel.label} 的冻结样本数应为 {N_STOCKS}")
        missing = set()
        missing_file = folder / "missing.csv"
        if missing_file.is_file():
            with missing_file.open(encoding="utf-8-sig", newline="") as stream:
                missing = {r["symbol"] for r in csv.DictReader(stream)}
        rows.extend(study_panel(panel, read_bars(folder / "prices.csv"), members, missing))
        print(f"已复算 {panel.label} 的 {HORIZON} 个起算日偏移", flush=True)
    write_csv(output, list(rows[0]), rows)
    return rows


def main():
    parser = argparse.ArgumentParser(description="复算两个冻结股票池的低位门槛与调仓起点敏感性")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--out", type=Path, help="逐起点 CSV，默认写入数据目录的 gate-phases.csv")
    args = parser.parse_args()
    output = args.out or args.data_dir / "gate-phases.csv"
    run_study(args.data_dir, output)
    print(f"已写入 {output}")


if __name__ == "__main__":
    main()
