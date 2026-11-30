"""Paired, non-overlapping event study of industry and fundamental confirmation."""

import csv
import json
from bisect import bisect_left
from pathlib import Path
from tempfile import NamedTemporaryFile

from .company_data import load_company_data
from .confirmation import LABELS, price_ranks, selections
from .confirmation_sample import PANEL, SIZE, prior_symbols
from .data import read_bars
from .diagnosis import market_sessions, path_marks
from .evaluation import _has_history, _net_return
from .holdout_data import panel_symbols
from .validation import FEE, HORIZON, STUDY_WARMUP, TOP, mean_or_none, paired_interval


def _period_outcomes(codes, paths, benchmark):
    net = [paths[c][2] for c in codes if c in paths]
    hits = [paths[c][3] for c in codes if c in paths and paths[c][3] is not None]
    wins5 = [paths[c][2] for c in codes if c in paths and paths[c][0] is not None and paths[c][0] > 0]
    avg = mean_or_none(net)
    return {"selected": len(codes), "measured": len(hits), "hits": sum(hits),
            "day5_winners": len(wins5), "relapses": sum(x <= 0 for x in wins5),
            "continued_rate": mean_or_none(hits), "mean_net": avg,
            "excess": avg - benchmark if avg is not None and benchmark is not None else None}


def _comparison(periods, reference):
    rates = [(p["strategies"]["confirmed"]["continued_rate"], p["strategies"][reference]["continued_rate"])
             for p in periods]
    differences = [a - b if a is not None and b is not None else None for a, b in rates]
    pairs = [(a, b) for a, b in rates if a is not None and b is not None]
    lo, hi = paired_interval(differences)
    return {"reference": reference, "label": LABELS[reference], "periods": len(pairs),
            "confirmed_rate": mean_or_none(a for a, b in pairs), "reference_rate": mean_or_none(b for a, b in pairs),
            "delta": mean_or_none(differences), "ci_low": lo, "ci_high": hi}


def build_study(days, sessions, traded, indices, store, members, ranks):
    periods = []
    coverage = dict(total=0, industry=0, financial=0, both=0)
    for i in indices:
        window = sessions[i - STUDY_WARMUP + 1:i + 1]
        picks, factors, _ = selections(window, days[i], store, TOP, ranked=ranks[i])
        for f in factors.values():
            industry, financial = f["industry_pass"] is not None, f["financial_pass"] is not None
            coverage["total"] += 1
            coverage["industry"] += industry
            coverage["financial"] += financial
            coverage["both"] += industry and financial
        picks["pool"] = sorted(c for c in sessions[i] if _has_history(traded[c], i))
        paths = {}
        for c in picks["pool"]:
            net20 = _net_return(c, sessions, traded[c], i, HORIZON, FEE)
            if net20 is not None:
                net5, net10, sustained = path_marks(c, sessions, i, FEE, net20)
                paths[c] = (net5, net10, net20, sustained)
        benchmark = mean_or_none(v[2] for v in paths.values())
        rows = {key: _period_outcomes(codes, paths, benchmark) for key, codes in picks.items()}
        observed = {c: dict(zip(("net5", "net10", "net20", "sustained"), paths[c]))
                    for c in factors if c in paths}
        periods.append({"date": str(days[i]), "entry": str(days[i + 1]), "exit": str(days[i + HORIZON]),
                        "strategies": rows, "selections": {k: codes for k, codes in picks.items() if k != "pool"},
                        "factors": factors, "outcomes": observed})
    if not periods:
        raise ValueError("无完整留出观察期")
    summary = []
    for key, label in LABELS.items():
        rows = [p["strategies"][key] for p in periods]
        counts = {field: sum(r[field] for r in rows)
                  for field in ("selected", "measured", "hits", "relapses", "day5_winners")}
        summary.append({"strategy": key, "label": label, **counts,
                        "active_periods": sum(bool(r["selected"]) for r in rows),
                        "continued_rate": mean_or_none(r["continued_rate"] for r in rows),
                        "mean_net_return": mean_or_none(r["mean_net"] for r in rows),
                        "mean_excess_return": mean_or_none(r["excess"] for r in rows),
                        "relapse_rate": counts["relapses"] / counts["day5_winners"] if counts["day5_winners"] else None})
    comparisons = [_comparison(periods, k) for k in
                   ("pool", "improved", "covered", "industry_only", "fundamental_only")]
    supported = all(r["periods"] >= 8 and r["ci_low"] is not None and r["ci_low"] > 0
                    for r in comparisons[:2])
    return {"title": "行业与基本面确认 · 独立股票样本", "period_start": periods[0]["date"],
            "period_end": periods[-1]["exit"], "universe_size": len(members), "periods": len(periods),
            "strategies": summary, "comparisons": comparisons, "coverage": coverage,
            "protocol": "2024 年末中证 500 中另取 180 只股票，剔除前两组留出股票。每 20 个交易日选股，次日开盘入场，单边成本 10 基点。",
            "note": "同行和财报覆盖按截断排名前的价格合格事件计数。命中率按有可测样本的信号日等权。"
                    "回落率按第 5 日已盈利的可测股票事件计数。稀疏行业、无法还原的报表及不可观测的退出会影响样本构成。"
                    "新样本与上轮同期留出共享市场环境。",
            "success_criterion_met": supported,
            "verdict": "本组留出支持双确认改善持续回升命中率" if supported else "本组留出未证实双确认能稳定提高持续回升命中率",
            "observations": periods}


def _study_inputs(bars):
    days, sessions, traded = market_sessions(bars)
    indices = range(max(STUDY_WARMUP - 1, bisect_left(days, PANEL.first_signal)), len(days) - HORIZON, HORIZON)
    ranks = {i: price_ranks(sessions[i - STUDY_WARMUP + 1:i + 1], days[i]) for i in indices}
    return days, sessions, traded, indices, ranks


def run_confirmation(data_dir: Path):
    folder = data_dir / "holdouts" / PANEL.key
    members = panel_symbols(folder)
    if len(members) != SIZE or members & prior_symbols(data_dir):
        raise ValueError("新样本数量或独立性检查失败")
    with (folder / "missing.csv").open(encoding="utf-8-sig", newline="") as handle:
        missing = {r["symbol"] for r in csv.DictReader(handle)}
    bars = read_bars(folder / "prices.csv")
    if {b.symbol for b in bars} != members - missing or not missing <= members:
        raise ValueError("行情与冻结样本或缺失名单不一致")
    if any(not PANEL.start <= b.date <= PANEL.end for b in bars):
        raise ValueError("行情超出冻结区间")
    days, sessions, traded, indices, ranks = _study_inputs(bars)
    targets = {(days[i], c.symbol) for i in indices for c in ranks[i]}
    store = load_company_data(members, [days[i] for i in indices], data_dir / "company-cache",
                              filing_targets=targets)
    report = build_study(days, sessions, traded, indices, store, members, ranks)
    report["missing_symbols"] = sorted(missing)
    live_file = data_dir / "hs300-20261127.csv"
    if live_file.is_file():
        with live_file.open(encoding="utf-8-sig", newline="") as handle:
            excluded = members.intersection(r["symbol"] for r in csv.DictReader(handle))
        unused = members - excluded
        sd, ss, st, si, sr = _study_inputs([b for b in bars if b.symbol in unused])
        if [sd[i] for i in si] != [days[i] for i in indices]:
            raise ValueError("两个股票池的信号日期不一致")
        secondary = build_study(sd, ss, st, si, store, unused, sr)
        report["strict_overlap_check"] = {k: secondary[k] for k in ("universe_size", "periods", "comparisons", "verdict")}
        report["strict_overlap_check"]["excluded"] = sorted(excluded)
    with NamedTemporaryFile(mode="w", dir=data_dir, encoding="utf-8", delete=False) as handle:
        tmp = Path(handle.name)
    try:
        tmp.write_text(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2), encoding="utf-8")
        tmp.replace(data_dir / "confirmation-validation.json")
    finally:
        tmp.unlink(missing_ok=True)
    print(report["verdict"])
    for r in report["comparisons"]:
        delta = f'{r["delta"] * 100:+.2f} 个百分点' if r["delta"] is not None else "不可测"
        print(f'对照{r["label"]}，{r["periods"]} 个共同可测期，命中率差 {delta}')
    return report
