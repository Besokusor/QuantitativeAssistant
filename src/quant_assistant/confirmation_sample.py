"""Download the untouched cross-sectional cohort without replacing missing stocks."""

from datetime import date
from hashlib import sha256

from .data import read_bars, write_bars, write_csv
from .holdout_data import PANELS, Panel, _universe, panel_symbols
from .prices import MissingPriceHistory, _read_prices, _session


PANEL = Panel("confirmation", "新增中证 500 样本", date(2024, 12, 31), date(2024, 1, 1),
              date(2025, 2, 24), date(2026, 11, 27))
SIZE = 180


def prior_symbols(data_dir):
    excluded = set()
    for old in PANELS:
        symbols = panel_symbols(data_dir / "holdouts" / old.key)
        if len(symbols) != 120:
            raise ValueError("原留出名单不完整")
        excluded.update(symbols)
    return excluded


def prepare_sample(data_dir):
    folder = data_dir / "holdouts" / PANEL.key
    excluded = prior_symbols(data_dir)
    stamp = PANEL.pool_date.isoformat()
    missing, bars = [], []
    with _session() as bs:
        pool = _universe(bs.query_zz500_stocks(date=stamp), PANEL, 500)
        large = _universe(bs.query_hs300_stocks(date=stamp), PANEL, 300)
        if {r["code"] for r in pool} & {r["code"] for r in large}:
            raise ValueError("同期成分池交叉")
        available = [r for r in pool if r["code"] not in excluded]
        members = sorted(available, key=lambda r: sha256(
            ("qa-confirmation-v1:" + r["code"]).encode()).digest())[:SIZE]
        if len(members) != SIZE:
            raise ValueError("历史名单不足")
        write_csv(folder / "members.csv", ["updateDate", "code", "code_name"], members)
        for i, member in enumerate(members, 1):
            code = member["code"]
            path = folder / "quotes" / f"{code}.csv"
            if path.exists():
                rows = read_bars(path)
                if not rows or any(r.symbol != code or not PANEL.start <= r.date <= PANEL.end for r in rows):
                    raise ValueError(f"缓存与股票代码或区间不符 {path}")
            else:
                try:
                    rows = _read_prices(bs, [code], PANEL.start, PANEL.end)
                except MissingPriceHistory as exc:
                    missing.append({"symbol": code, "reason": str(exc)})
                    continue
                write_bars(path, rows)
            bars.extend(rows)
            if i % 30 == 0:
                print(f"新增股票行情 {i}/{SIZE}", flush=True)
    write_bars(folder / "prices.csv", sorted(bars, key=lambda b: (b.date, b.symbol)))
    write_csv(folder / "missing.csv", ["symbol", "reason"], missing)
