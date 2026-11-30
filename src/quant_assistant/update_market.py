"""Download and publish one complete, dated CSI 300 screen in a dedicated worker."""

import errno
import os
import socket
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import asdict
from datetime import date, datetime, time, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from .company_data import load_company_data
from .confirmation import selections
from .data import read_bars, write_bars, write_csv
from .diagnosis import market_sessions
from .market_time import SHANGHAI
from .prices import PriceDataError, _A_SHARE, _SessionError, _read_prices, _rows, _session
from .signals import STRATEGIES, STRATEGY_LOOKBACK, rank_candidates
from .snapshots import CHART_HISTORY, DATABASE, store_screen


TOP = 10
RUN_TABLE = ("CREATE TABLE IF NOT EXISTS market_updates "
             "(day TEXT PRIMARY KEY, members_as_of TEXT, universe INTEGER)")


@contextmanager
def _update_lock(cache):
    # SQLite releases the write reservation even if the worker is terminated.
    with closing(sqlite3.connect(cache / "update-lock.sqlite3", timeout=0)) as db:
        try:
            db.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            if "locked" in str(exc).lower():
                raise RuntimeError("另一个进程正在更新此数据目录，请等待完成后重试。") from exc
            raise
        try:
            yield
        finally:
            db.rollback()


def _calendar(bs, now):
    today = now.date()
    start = today - timedelta(days=455)
    calendar = {}
    result = bs.query_trade_dates(start_date=start.isoformat(), end_date=today.isoformat())
    for r in _rows(result, ("calendar_date", "is_trading_day"), "交易日历"):
        day = date.fromisoformat(r["calendar_date"])
        if day in calendar or not start <= day <= today or r["is_trading_day"] not in {"0", "1"}:
            raise PriceDataError("交易日历有重复、越界或无效记录，请稍后重试。")
        calendar[day] = r["is_trading_day"] == "1"
    if len(calendar) != (today - start).days + 1:
        raise PriceDataError(f"交易日历未完整覆盖至上海日期 {today}，无法核实最近收盘日。")
    closed = sorted(d for d, traded in calendar.items()
                    if traded and (d < today or now.time() >= time(15)))
    required = max(CHART_HISTORY, *STRATEGY_LOOKBACK.values())
    if len(closed) < required:
        raise PriceDataError(f"交易日历不足策略预热所需的 {required} 个交易日。")
    return closed[-required:]


def _members(bs, calendar):
    target = calendar[-1]
    rows = _rows(bs.query_hs300_stocks(date=str(target)), ("updateDate", "code", "code_name"),
                 "沪深 300 成分及名称")
    members, stamps = {}, set()
    for row in rows:
        code, name = row["code"], row["code_name"].strip()
        stamp = date.fromisoformat(row["updateDate"])
        if not _A_SHARE.fullmatch(code) or not name or code in members:
            raise PriceDataError("沪深 300 成分的代码或名称无效，或有重复记录。")
        members[code] = name
        stamps.add(stamp)
    if len(members) != 300 or len(stamps) != 1:
        raise PriceDataError(f"沪深 300 应有完整同日名单，实收 {len(members)} 只及 {len(stamps)} 个快照日期。")
    stamp = stamps.pop()
    if not calendar[-10] <= stamp <= target:
        raise PriceDataError(f"成分快照日期 {stamp} 超出最近十个交易日至 {target} 的核验范围。")
    return members, stamp


def _check_quotes(bars, code, market_days, target):
    dates = {b.date for b in bars}
    if (not dates or target not in dates or len(dates) != len(bars) or not dates <= market_days
            or any(b.symbol != code for b in bars)):
        raise PriceDataError(f"{code} 缺少 {target} 的完整收盘日线，或日线与交易日历不符，请稍后重试。")
    first = min(dates)
    if any(d >= first and d not in dates for d in market_days):
        raise PriceDataError(f"{code} 自首条可用复权行情 {first} 起缺少交易日，请稍后重试。")


def _stock_history(bs, code, days, cache, progress):
    path = cache / "quotes" / f"{code}.csv"
    calendar = set(days)
    previous = []
    if path.is_file():
        try:
            previous = [b for b in read_bars(path) if days[0] <= b.date <= days[-1]]
            if previous and previous[0].date == days[0]:
                end = previous[-1].date
                _check_quotes(previous, code, {d for d in calendar if d <= end}, end)
            else:
                # Distinguish a recent IPO from a shorter prior request by fetching its full window.
                previous = []
        except (ValueError, PriceDataError):
            previous = []
    if previous and previous[-1].date == days[-1]:
        return previous, False
    result = None
    if previous:
        # Provider adjustments or a restated overlapping quote invalidate the cached window.
        anchor = previous[-5].date if len(previous) >= 5 else previous[0].date
        fresh = _read_prices(bs, [code], anchor, days[-1])
        overlap = [b for b in fresh if b.date <= previous[-1].date]
        if overlap == [b for b in previous if b.date >= anchor]:
            result = [b for b in previous if b.date < anchor] + fresh
        else:
            progress(f"{code} 重叠行情有变化，正在重新下载完整复权窗口")
    if result is None:
        result = _read_prices(bs, [code], days[0], days[-1])
    _check_quotes(result, code, calendar, days[-1])
    write_bars(path, result)
    return result, True


def _market_inputs(directory, now, progress):
    progress("正在核验交易日历和沪深 300 成分")
    with _session() as bs:
        days = _calendar(bs, now)
        day = days[-1]
        members, stamp = _members(bs, days)
        progress(f"最近已收盘交易日 {day}，成分快照 {stamp}，共 {len(members)} 只")
        cache = directory / ".market-cache"
        bars, downloaded = [], 0
        calendar = set(days)
        for index, code in enumerate(sorted(members), 1):
            cached, fetched = _stock_history(bs, code, days, cache, progress)
            downloaded += int(fetched)
            bars.extend(cached)
            if index % 10 == 0 or index == len(members):
                progress(f"已校验 {index}/{len(members)} 只股票日线，本次下载 {downloaded} 只")
        if {b.date for b in bars} != calendar or not any(b.volume > 0 for b in bars if b.date == day):
            raise PriceDataError("全池日线缺少交易日或最近一日无成交，无法发布。")
        write_csv(cache / "members.csv", ("symbol", "name"),
                  ({"symbol": code, "name": members[code]} for code in sorted(members)))
    return day, members, stamp, bars, downloaded


def _screen(directory, day, members, bars, progress):
    records = []
    counts = {}
    price_rank = rank_candidates(bars, day, len(members), strategy="improved")
    for strategy in STRATEGIES:
        progress(f"正在筛选 {strategy}")
        ranked = price_rank[:TOP] if strategy == "improved" else rank_candidates(bars, day, TOP, strategy=strategy)
        records.extend({"strategy": strategy, "rank": i, "name": members[c.symbol], **asdict(c)}
                       for i, c in enumerate(ranked, 1))
        counts[strategy] = len(ranked)
    progress(f"正在核对 {len(price_rank)} 只价格合格股票的行业和已披露财报")
    confirmed = []
    if price_rank:
        eligible = {c.symbol for c in price_rank}
        store = load_company_data(members, [day], directory / "company-cache", financial_symbols=eligible,
                                  filing_targets={(day, code) for code in eligible})
        _, sessions, _ = market_sessions(bars)
        picks, factors, _ = selections(sessions[-252:], day, store, TOP, ranked=price_rank)
        industry_known = sum(f["industry_pass"] is not None for f in factors.values())
        financial_known = sum(f["financial_pass"] is not None for f in factors.values())
        progress(f"行业条件可测 {industry_known}/{len(price_rank)}，财报可核查 {financial_known}/{len(price_rank)}")
        by_code = {c.symbol: c for c in price_rank}
        confirmed = [{"strategy": "confirmed", "rank": i, "name": members[code], **asdict(by_code[code]),
                      **factors[code]} for i, code in enumerate(picks["confirmed"], 1)]
    records.extend(confirmed)
    counts["confirmed"] = len(confirmed)
    return records, counts


def _publish(directory, staged, day, stamp, universe):
    with closing(sqlite3.connect(staged)) as incoming, incoming:
        incoming.execute(RUN_TABLE)
        incoming.execute("INSERT INTO market_updates VALUES (?,?,?)", (str(day), str(stamp), universe))
        incoming.execute("DELETE FROM exports")  # Staging CSV is private to this job.
    destination = directory / DATABASE
    try:
        # Make an entirely new database visible already populated, in one filesystem operation.
        if os.name == "nt":
            staged.rename(destination)  # Windows refuses to replace an existing file.
        else:
            os.link(staged, destination)
        return
    except FileExistsError:
        pass
    except OSError as exc:
        # Some removable/network volumes do not implement links or exclusive renames.
        if exc.errno not in {errno.EPERM, errno.EACCES, errno.ENOSYS, errno.ENOTSUP, errno.EXDEV}:
            raise
    with closing(sqlite3.connect(destination, timeout=30)) as db, db:
        db.execute("ATTACH DATABASE ? AS incoming", (str(staged),))
        db.execute("BEGIN IMMEDIATE")
        for table in ("screens", "charts", "exports"):
            if not db.execute("SELECT 1 FROM main.sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                schema = db.execute("SELECT sql FROM incoming.sqlite_master WHERE type='table' AND name=?",
                                    (table,)).fetchone()[0]
                db.execute(schema)
        db.execute(RUN_TABLE)
        db.execute("DELETE FROM charts WHERE EXISTS (SELECT 1 FROM incoming.screens AS s "
                   "WHERE s.day=charts.day AND s.strategy=charts.strategy)")
        db.execute("INSERT OR REPLACE INTO screens SELECT * FROM incoming.screens")
        db.execute("INSERT OR REPLACE INTO charts SELECT * FROM incoming.charts")
        db.execute("INSERT OR REPLACE INTO market_updates SELECT * FROM incoming.market_updates")


def run_market_update(directory, progress):
    """Run in a dedicated worker process. Only complete screens reach the dashboard."""
    directory = Path(directory).resolve()
    cache = directory / ".market-cache"
    cache.mkdir(parents=True, exist_ok=True)
    with _update_lock(cache):
        now = datetime.now(SHANGHAI)
        previous_timeout = socket.getdefaulttimeout()
        socket.setdefaulttimeout(20)  # Includes the SDK's initial socket connect and login.
        try:
            for attempt in range(2):
                try:
                    day, members, stamp, bars, downloaded = _market_inputs(directory, now, progress)
                    break
                except _SessionError:
                    if attempt:
                        raise
                    progress("行情连接中断，正在重新登录并复用已校验的日线")
            records, counts = _screen(directory, day, members, bars, progress)
        finally:
            socket.setdefaulttimeout(previous_timeout)
        progress("筛选完成，正在发布候选、股票名称和走势图")
        with TemporaryDirectory(dir=cache) as staging:
            staged = Path(staging)
            columns = list(dict.fromkeys(k for r in records for k in r)) or ["date", "strategy", "rank", "symbol"]
            store_screen(staged / "rows.csv", columns, records, day=day, strategies=counts, bars=bars)
            _publish(directory, staged / DATABASE, day, stamp, len(members))
    return {"date": str(day), "members_as_of": str(stamp), "universe_size": len(members),
            "counts": counts, "total_candidates": len(records), "downloaded": downloaded}
