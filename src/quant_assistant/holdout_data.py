"""Reproduce the two pre-specified validation cohorts from historical index snapshots."""

import csv
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
from pathlib import Path

from .data import read_bars, write_bars, write_csv
from .prices import MissingPriceHistory, _rows, _session, _read_prices


@dataclass(frozen=True)
class Panel:
    key: str
    label: str
    pool_date: date
    start: date
    first_signal: date
    end: date


PANELS = (
    Panel("earlier", "历史时段 · 沪深 300", date(2019, 12, 31), date(2018, 10, 1),
          date(2020, 1, 1), date(2023, 12, 29)),
    Panel("other_stocks", "同期股票 · 中证 500", date(2024, 12, 31), date(2024, 1, 1),
          date(2025, 2, 24), date(2026, 11, 27)),
)
N_STOCKS = 120


def _universe(result, panel, expected):
    members = list(_rows(result, ("code", "updateDate", "code_name"), panel.label))
    stamps = {r["updateDate"] for r in members}
    codes = {r["code"] for r in members}
    if len(stamps) != 1 or date.fromisoformat(next(iter(stamps))) > panel.pool_date:
        raise ValueError(f"{panel.label} 成分快照日期无效")
    if len(codes) != expected or len(members) != expected:
        raise ValueError(f"{panel.label} 成分数异常：{len(codes)}")
    return members


def prepare_holdouts(data_dir: Path) -> None:
    for panel in PANELS:
        folder = data_dir / "holdouts" / panel.key
        with _session() as bs:
            stamp = panel.pool_date.isoformat()
            large = _universe(bs.query_hs300_stocks(date=stamp), panel, 300)
            pool = large
            if panel.key == "other_stocks":
                pool = _universe(bs.query_zz500_stocks(date=stamp), panel, 500)
                if {r["code"] for r in pool} & {r["code"] for r in large}:
                    raise ValueError("同期中证500与诊断股票池出现重叠")
            selected = sorted(pool, key=lambda r: sha256(
                ("qa-holdout-v1:" + r["code"]).encode("utf-8")).digest())[:N_STOCKS]
            write_csv(folder / "members.csv", ["updateDate", "code", "code_name"], selected)
            bars = []
            missing = []
            for i, member in enumerate(selected, 1):
                code = member["code"]
                path = folder / "quotes" / f"{code}.csv"
                if path.exists():
                    rows = read_bars(path)
                    if any(b.symbol != code or not panel.start <= b.date <= panel.end for b in rows):
                        raise ValueError(f"缓存与已冻结的股票或日期不符：{path}")
                else:
                    try:
                        rows = _read_prices(bs, [code], panel.start, panel.end)
                    except MissingPriceHistory as exc:
                        missing.append({"symbol": code, "reason": str(exc)})
                        continue
                    write_bars(path, rows)
                bars.extend(rows)
                if i % 20 == 0:
                    print(f"{panel.label} {i}/{N_STOCKS}", flush=True)
        write_bars(folder / "prices.csv", sorted(bars, key=lambda b: (b.date, b.symbol)))
        write_csv(folder / "missing.csv", ["symbol", "reason"], missing)


def panel_symbols(folder: Path) -> set[str]:
    with (folder / "members.csv").open(encoding="utf-8-sig", newline="") as handle:
        return {row["code"] for row in csv.DictReader(handle)}
