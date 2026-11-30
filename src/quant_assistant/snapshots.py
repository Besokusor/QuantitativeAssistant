"""Keep dated screen results and the exact price window behind each pick."""

import csv
import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import date
from math import fsum, isfinite
from pathlib import Path

from .data import write_csv
from .signals import LOOKBACK


DATABASE = "screen-history.sqlite3"
CHART_HISTORY = LOOKBACK + 19
POOL_NAMES = {"hs300": "沪深 300", "all_a": "沪深 A 股", "mainland_a": "全 A 股（沪深北）"}


def snapshot_pool(directory):
    """Identify managed datasets, including snapshots published before pool IDs existed."""
    path = directory / DATABASE
    if path.is_file():
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "market_pool" in tables:
                row = db.execute("SELECT pool FROM market_pool WHERE id=1").fetchone()
                if not row or row[0] not in POOL_NAMES:
                    raise ValueError("快照股票池标识缺失或无效")
                return row[0]
            if "market_updates" in tables and "screens" in tables:
                row = db.execute("SELECT universe, EXISTS(SELECT 1 FROM screens WHERE "
                                 "screens.day=market_updates.day AND strategy='confirmed') "
                                 "FROM market_updates ORDER BY day DESC LIMIT 1").fetchone()
                if row:
                    if not row[1]:
                        return "mainland_a"
                    return "hs300" if row[0] == 300 else "all_a"
    if directory.parent.name == "pools" and directory.name in POOL_NAMES:
        return directory.name
    return None


def published_roster(directory, day):
    """Return the exact audit file committed with a dated screen."""
    path = directory / DATABASE
    if path.is_file():
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='market_rosters'").fetchone():
                row = db.execute("SELECT csv FROM market_rosters WHERE day=?", (day,)).fetchone()
                if row:
                    return row[0]
    return None


def chart_window(calendar, quotes):
    """Align closes and full-window MA20 to the screen's market calendar."""
    days = sorted(calendar)[-CHART_HISTORY:]
    prices = [quotes.get(d) for d in days]
    output = []
    for i in range(max(0, len(days) - LOOKBACK), len(days)):
        sample = prices[max(0, i - 19):i + 1]
        ma = fsum(sample) / 20 if len(sample) == 20 and None not in sample else None
        output.append((str(days[i]), prices[i], ma))
    return output


def _prior_export(path):
    """Preserve observable rows on the first overwrite of a legacy candidate CSV."""
    if not path.is_file():
        return {}
    groups = defaultdict(list)
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not {"date", "strategy", "rank", "symbol"} <= set(reader.fieldnames or []):
            return {}
        for row in reader:
            groups[(date.fromisoformat(row["date"]).isoformat(), row["strategy"])].append(row)
    return groups


def store_screen(path, columns, rows, *, day, strategies, bars):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    groups = {strategy: [] for strategy in strategies}
    quotes = {r["symbol"]: {} for r in rows}
    calendar = set()
    universe = set()
    for bar in bars:
        if bar.date > day:
            continue
        calendar.add(bar.date)
        universe.add(bar.symbol)
        if bar.symbol in quotes and isfinite(bar.volume) and bar.volume > 0 and isfinite(bar.close) and bar.close > 0:
            quotes[bar.symbol][bar.date] = bar.close
    chart_days = sorted(calendar)[-CHART_HISTORY:]
    charts = {code: json.dumps(chart_window(chart_days, close)) for code, close in quotes.items()}
    for row in rows:
        groups[row["strategy"]].append(row)
    with closing(sqlite3.connect(path.parent / DATABASE, timeout=30)) as conn, conn:
        conn.execute("CREATE TABLE IF NOT EXISTS screens (day TEXT, strategy TEXT, version INTEGER, "
                     "universe INTEGER, records TEXT, PRIMARY KEY(day,strategy))")
        conn.execute("CREATE TABLE IF NOT EXISTS charts (day TEXT, strategy TEXT, symbol TEXT, "
                     "points TEXT, PRIMARY KEY(day,strategy,symbol))")
        conn.execute("CREATE TABLE IF NOT EXISTS exports (name TEXT PRIMARY KEY)")
        conn.execute("BEGIN IMMEDIATE")
        if path.is_file():
            prior_version = path.stat().st_mtime_ns
            for (prior_day, strategy), prior in _prior_export(path).items():
                conn.execute("INSERT INTO screens VALUES (?,?,?,NULL,?) ON CONFLICT(day,strategy) "
                             "DO NOTHING", (prior_day, strategy, prior_version, json.dumps(prior)))
        write_csv(path, columns, rows)
        version = path.stat().st_mtime_ns
        conn.execute("INSERT OR IGNORE INTO exports VALUES (?)", (path.name,))
        for strategy, picks in groups.items():
            conn.execute("INSERT OR REPLACE INTO screens VALUES (?,?,?,?,?)",
                         (str(day), strategy, version, len(universe), json.dumps(picks, default=str, allow_nan=False)))
            conn.execute("DELETE FROM charts WHERE day=? AND strategy=?", (str(day), strategy))
            conn.executemany("INSERT INTO charts VALUES (?,?,?,?)",
                             [(str(day), strategy, r["symbol"], charts[r["symbol"]]) for r in picks])


def read_screens(directory, *, coverage=None):
    path = directory / DATABASE
    if path.is_file():
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            conn.execute("BEGIN")
            if coverage is not None and conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='market_rosters'").fetchone():
                coverage.update((d, json.loads(counts)) for d, counts in conn.execute(
                    "SELECT day,coverage FROM market_rosters"))
            for day, strategy, version, universe, records in conn.execute(
                    "SELECT day,strategy,version,universe,records FROM screens"):
                yield day, strategy, version, universe, json.loads(records)


def managed_exports(directory):
    path = directory / DATABASE
    if not path.is_file():
        return set()
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        return {row[0] for row in conn.execute("SELECT name FROM exports")}


def read_chart(directory, day, strategy, symbol):
    path = directory / DATABASE
    if path.is_file():
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            if strategy:
                row = conn.execute("SELECT points FROM charts WHERE day=? AND strategy=? AND symbol=?",
                                   (day, strategy, symbol)).fetchone()
            else:
                row = conn.execute("SELECT points FROM charts JOIN screens USING (day,strategy) "
                                   "WHERE day=? AND symbol=? ORDER BY version DESC,strategy LIMIT 1",
                                   (day, symbol)).fetchone()
            if row:
                return json.loads(row[0])
    return None
