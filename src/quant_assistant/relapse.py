"""Trace completed rebounds in previously examined cohorts, using the original price-only ranking."""

import argparse
import csv
import json
from bisect import bisect_left
from collections import Counter
from datetime import date
from functools import partial
from itertools import chain
from pathlib import Path
from statistics import fmean, median
from tempfile import NamedTemporaryFile

from .data import read_bars
from .diagnosis import market_sessions, path_marks
from .evaluation import _has_history, _net_return, _valid_quote
from .holdout_data import PANELS
from .signals import rank_candidates
from .validation import FEE, HORIZON, STUDY_WARMUP, TOP


DEFINITION = "信号日入选连续回升前十，次日开盘入场，第 5 日收盘覆盖双边成本，第 20 日收盘净收益不大于零。"
DEV_ID = "development"
DEFAULT_FACTOR_PANELS = (DEV_ID, "other_stocks")
DEFAULT_FINANCIAL_ONLY = ("earlier",)


def outcome(net5, net20, sustained):
    """Day 10 is optional for the relapse label, but required for a sustained rise."""
    if net5 is None or net20 is None:
        return "unmeasured"
    if net5 > 0 and net20 <= 0:
        return "relapse"
    if sustained:
        return "sustained"
    return "other"


def _net_on_close(bar, entry_open):
    return bar.close / entry_open * ((1 - FEE) / (1 + FEE)) - 1


def _name_map(path):
    if not path.is_file():
        return {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return {r.get("code") or r["symbol"]: r.get("code_name") or r["name"]
                for r in csv.DictReader(handle)}


def relapse_events(bars, panel_id, first_signal, names, factor_loader=None):
    days, sessions, traded = market_sessions(bars)
    start = max(STUDY_WARMUP - 1, bisect_left(days, first_signal))
    indices = range(start, len(days) - HORIZON, HORIZON)
    selected = []
    for idx in indices:
        history = chain.from_iterable(s.values() for s in sessions[idx - STUDY_WARMUP + 1:idx + 1])
        picks = rank_candidates(history, days[idx], TOP, strategy="improved")
        if picks:
            selected.append((idx, picks))
    factors_for = None
    if factor_loader and selected:
        targets = {(days[idx], stock.symbol) for idx, picks in selected for stock in picks}
        factors_for = factor_loader({b.symbol for b in bars}, [days[idx] for idx in indices], targets)
    events = []
    for idx, picks in selected:
        factors = factors_for(sessions[idx - 20:idx + 1], days[idx], [s.symbol for s in picks]) if factors_for else {}
        returns = {}
        for code in sessions[idx]:
            if _has_history(traded[code], idx):
                net = _net_return(code, sessions, traded[code], idx, HORIZON, FEE)
                if net is not None:
                    returns[code] = net
        pool_return = fmean(returns.values()) if returns else None
        for rank, stock in enumerate(picks, 1):
            code = stock.symbol
            net20 = returns.get(code)
            net5 = net10 = sustained = first_loss = None
            if net20 is not None:
                net5, net10, sustained = path_marks(code, sessions, idx, FEE, net20)
                if net5 is not None and net5 > 0:
                    entry = sessions[idx + 1][code].open
                    first_loss = next((str(days[idx + h]) for h in range(6, HORIZON + 1)
                                       if _valid_quote(b := sessions[idx + h].get(code))
                                       and _net_on_close(b, entry) <= 0), None)
            events.append({
                "panel": panel_id, "symbol": code, "name": names.get(code, ""), "rank": rank,
                "signal_date": str(days[idx]), "entry_date": str(days[idx + 1]),
                "day5": str(days[idx + 5]), "day10": str(days[idx + 10]), "exit_date": str(days[idx + HORIZON]),
                "net5": net5, "net10": net10, "net20": net20, "first_nonpositive_after5": first_loss,
                "benchmark_net20": pool_return, "status": outcome(net5, net20, sustained),
                "sustained_measured": sustained is not None,
                "range_position": stock.range_position, "lookback20": stock.momentum, "volatility20": stock.volatility,
                "factors": factors.get(code),
            })
    return events


def _median(events, key):
    values = [e[key] for e in events if e.get(key) is not None]
    return median(values) if values else None


def factor_attribution(winners):
    """Tabulate outcomes conditional on both signals being observable before entry."""
    matched = []
    observed = []
    for event in winners:
        f = event.get("factors") or {}
        if f:
            observed.append(f)
        if isinstance(f.get("industry_pass"), bool) and isinstance(f.get("financial_pass"), bool):
            matched.append(event)

    def rates(group):
        relapses = sum(e["status"] == "relapse" for e in group)
        sustained = sum(e["status"] == "sustained" for e in group)
        measured = sum(e["sustained_measured"] for e in group)
        return {"n": len(group), "relapses": relapses, "relapse_rate": relapses / len(group) if group else None,
                "sustained_measured": measured, "sustained": sustained,
                "sustained_rate": sustained / measured if measured else None}

    cells = []
    for industry, financial in ((True, True), (True, False), (False, True), (False, False)):
        group = [e for e in matched if e["factors"]["industry_pass"] == industry
                 and e["factors"]["financial_pass"] == financial]
        cells.append({"industry_pass": industry, "financial_pass": financial, **rates(group)})
    financial_cells = []
    for passed in (True, False):
        group = [e for e in winners if (e.get("factors") or {}).get("financial_pass") is passed]
        financial_cells.append({"financial_pass": passed, **rates(group)})
    groups = {}
    for status in ("relapse", "sustained"):
        factors = [e["factors"] for e in matched if e["status"] == status]
        groups[status] = {
            "total": sum(e["status"] == status for e in winners), "comparable": len(factors),
            "positive_industry": sum(f["industry_pass"] for f in factors),
            "positive_financial": sum(f["financial_pass"] for f in factors),
            "positive_both": sum(f["industry_pass"] and f["financial_pass"] for f in factors),
            "median_industry_excess": _median(factors, "industry_excess"),
            "median_revenue_yoy": _median(factors, "revenue_yoy"),
            "median_profit_yoy": _median(factors, "profit_yoy"),
        }
    return {
        "day5_winners": len(winners), "assessed": len(observed), "comparable": len(matched),
        "industry_measured": sum(isinstance(f.get("industry_pass"), bool) for f in observed),
        "financial_measured": sum(isinstance(f.get("financial_pass"), bool) for f in observed),
        "cells": cells, "groups": groups, "financial_cells": financial_cells,
    }


def summarize(events):
    counts = Counter(e["status"] for e in events)
    winners = [e for e in events if e["net5"] is not None and e["net5"] > 0 and e["net20"] is not None]
    failures = [e for e in winners if e["status"] == "relapse"]
    sustainable = [e for e in winners if e["status"] == "sustained"]
    return {
        "selected": len(events), "measured": len(events) - counts["unmeasured"],
        "sustained_measured": sum(e["sustained_measured"] for e in events),
        "day5_winners": len(winners), "relapses": len(failures), "sustained": len(sustainable),
        "relapse_stocks": len({e["symbol"] for e in failures}),
        "relapse_rate": len(failures) / len(winners) if winners else None,
        "failed_by_day10": sum(e["net10"] is not None and e["net10"] <= 0 for e in failures),
        "failed_day10_measured": sum(e["net10"] is not None for e in failures),
        "relapses_in_down_pool": sum(e["benchmark_net20"] <= 0 for e in failures),
        "attribution": factor_attribution(winners),
        "groups": {
            status: {key: _median(group, key) for key in
                     ("range_position", "lookback20", "volatility20", "net5", "net10", "net20", "benchmark_net20")}
            for status, group in (("relapse", failures), ("sustained", sustainable))
        },
    }


def run_relapses(data_dir, factor_panels=DEFAULT_FACTOR_PANELS, financial_only_panels=DEFAULT_FINANCIAL_ONLY):
    development_names = _name_map(data_dir / "stock-names.csv")
    # The original member snapshot, when available, also lists companies later removed from the index.
    development_names.update(_name_map(data_dir.parent / ".uv-cache" / "hs300-list-2024-12-31.csv"))
    sources = [(DEV_ID, "原诊断 · 沪深 300", data_dir / "hs300-cohort-20241231.csv",
                date(2024, 1, 1), date(2025, 2, 24), date(2026, 11, 27), development_names)]
    for spec in PANELS:
        folder = data_dir / "holdouts" / spec.key
        sources.append((spec.key, spec.label, folder / "prices.csv", spec.start, spec.first_signal,
                        spec.end, _name_map(folder / "members.csv")))
    events, panels, examples = [], [], []

    def prepare_factors(symbols, signal_dates, targets, with_industries):
        from .company_data import load_company_data
        from .confirmation import factor_rows, financial_fields

        pool = symbols if with_industries else {code for _, code in targets}
        days = signal_dates if with_industries else {day for day, _ in targets}
        store = load_company_data(pool, days, cache_dir=data_dir / "company-cache", filing_targets=targets,
                                  industries_required=with_industries)

        def for_day(history, day, picks):
            if not with_industries:
                return {code: {"industry": None, "industry_date": None, "industry_status": "not_requested",
                               "industry_pass": None, "industry_excess": None, "peer_count": None,
                               **financial_fields(store.asof(day, code))} for code in picks}
            rows = factor_rows(history, day, store, picks)
            for row in rows.values():
                if row["industry"] is None:
                    row["industry_status"] = "missing_industry"
                elif row["industry_excess"] is None:
                    row["industry_status"] = "insufficient_peers"
                else:
                    row["industry_status"] = "ok"
            return rows

        return for_day

    for panel, label, path, start, first_signal, end, names in sources:
        bars = [b for b in read_bars(path) if start <= b.date <= end]
        coverage = "industry_and_financial" if panel in factor_panels else (
            "financial_only" if panel in financial_only_panels else "not_requested")
        loader = None
        if coverage != "not_requested":
            loader = partial(prepare_factors, with_industries=coverage == "industry_and_financial")
        group = relapse_events(bars, panel, first_signal, names, loader)
        summary = summarize(group)
        panels.append({"id": panel, "label": label, "factor_coverage": coverage, **summary})
        events.extend(group)
        failures = [e for e in group if e["status"] == "relapse"]
        if failures:
            midpoint = median(e["net20"] for e in failures)
            examples.append(min(failures, key=lambda e: (abs(e["net20"] - midpoint), e["signal_date"], e["symbol"])))
    result = {"title": "反弹后又跌的股票", "definition": DEFINITION, "panels": panels,
              "factor_panels": list(factor_panels), "financial_only_panels": sorted(set(financial_only_panels) - set(factor_panels)),
              "total": summarize(events), "events": events, "examples": examples}
    with NamedTemporaryFile(dir=data_dir, mode="w", encoding="utf-8", delete=False) as stream:
        temp = Path(stream.name)
        try:
            json.dump(result, stream, ensure_ascii=False, allow_nan=False, indent=2)
        except (TypeError, ValueError, OSError):
            stream.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        temp.replace(data_dir / "relapses.json")
    finally:
        temp.unlink(missing_ok=True)
    return result


def main():
    parser = argparse.ArgumentParser(description="复核三个已研究样本中的连续回升候选")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--factor-panels", nargs="*", choices=(DEV_ID, *(panel.key for panel in PANELS)),
                        default=DEFAULT_FACTOR_PANELS, help="同时加载行业和财报的样本组")
    parser.add_argument("--financial-only-panels", nargs="*", choices=(DEV_ID, *(panel.key for panel in PANELS)),
                        default=DEFAULT_FINANCIAL_ONLY, help="只加载财报的样本组；与全因子组重复时优先全因子")
    args = parser.parse_args()
    result = run_relapses(args.data_dir, args.factor_panels, args.financial_only_panels)
    print(f'{result["total"]["day5_winners"]} 个第5日盈利事件中，{result["total"]["relapses"]} 个到第20日净亏或持平')


if __name__ == "__main__":
    main()
