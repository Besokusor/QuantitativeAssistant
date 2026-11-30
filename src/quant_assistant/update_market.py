"""Download and publish one dated market screen in a dedicated worker."""

import csv
import errno
import json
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
from .market_time import SHANGHAI
from .prices import PriceDataError, UnadjustedHistory, _A_SHARE, _SessionError, _read_prices, _rows, _session
from .signals import STRATEGIES, STRATEGY_LOOKBACK, ScreeningWindow
from .snapshots import CHART_HISTORY, DATABASE, POOL_NAMES, snapshot_pool, store_screen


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


def _ordinary_share(code):
    """Use the exchanges' ordinary-share code ranges, excluding depositary receipts."""
    if not _A_SHARE.fullmatch(code):
        return False
    if code.startswith("sh."):
        return code.startswith(("sh.600", "sh.601", "sh.603", "sh.605", "sh.688"))
    return ("sz.000001" <= code <= "sz.000999" or "sz.001200" <= code <= "sz.004999"
            or "sz.300000" <= code <= "sz.309799")


def _all_a_listing(bs, day):
    fields = ("code", "code_name", "tradeStatus")
    listing = bs.query_all_stock(day=day.isoformat())
    members, statuses = {}, {}
    for row in _rows(listing, fields, "沪深当日证券名单"):
        code = row["code"]
        if not _ordinary_share(code):
            continue
        name = row["code_name"].strip()
        if not name or code in members or row["tradeStatus"] not in {"0", "1"}:
            raise PriceDataError(f"沪深 A 股名单的名称、交易状态或代码重复有误：{code}")
        members[code] = name  # Suspended stocks remain members of the dated universe.
        statuses[code] = row["tradeStatus"]
    if not all(any(c.startswith(prefix) for c in members) for prefix in ("sh.60", "sh.688", "sz.00", "sz.30")):
        raise PriceDataError(f"{day} 的沪深 A 股名单不完整，未覆盖沪深主板、科创板和创业板。")
    # The market-wide daily file includes identified trading dates and suspended
    # securities. Compare codes, not counts, and never use its raw prices to rank.
    daily = bs.query_daily_history_k_AStock(date=day.isoformat())
    observed = {}
    for row in _rows(daily, ("date", "code", "tradestatus"), "全市场收盘日线"):
        code = row["code"]
        if not _ordinary_share(code):
            continue
        if row["date"] != day.isoformat() or code in observed or row["tradestatus"] not in {"0", "1"}:
            raise PriceDataError(f"{code} 全市场日线的日期、交易状态有误或记录重复。")
        observed[code] = row["tradestatus"]
    if statuses != observed:
        different = sorted(code for code in statuses.keys() | observed.keys()
                           if statuses.get(code) != observed.get(code))
        raise PriceDataError(f"{day} 沪深 A 股名单 {len(statuses)} 只、全市场日线 {len(observed)} 只，"
                             f"{len(different)} 只代码或交易状态不一致（{', '.join(different[:5])}），请稍后重试。")
    return members, statuses


def _all_a_members(bs, day):
    members, _ = _all_a_listing(bs, day)
    return members, day


def _check_quotes(bars, code, market_days, target):
    dates = {b.date for b in bars}
    if (not dates or target not in dates or len(dates) != len(bars) or not dates <= market_days
            or any(b.symbol != code for b in bars)):
        raise PriceDataError(f"{code} 缺少 {target} 的完整收盘日线，或日线与交易日历不符，请稍后重试。")
    first = min(dates)
    if any(d >= first and d not in dates for d in market_days):
        raise PriceDataError(f"{code} 自首条可用复权行情 {first} 起缺少交易日，请稍后重试。")


def _stock_history(bs, code, days, cache, progress, seed_cache=None):
    path = cache / "quotes" / f"{code}.csv"
    source = seed_cache / "quotes" / path.name if seed_cache and not path.is_file() else path
    calendar = set(days)
    previous = []
    if source.is_file():
        try:
            previous = [b for b in read_bars(source) if days[0] <= b.date <= days[-1]]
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
        try:
            fresh = _read_prices(bs, [code], anchor, days[-1])
        except UnadjustedHistory:
            # A fresh anchor contradicts prices already known to be adjusted.
            fresh = []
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


def _listing_date(bs, code):
    rows = list(_rows(bs.query_stock_basic(code=code), ("code", "ipoDate"), "上市日期"))
    if len(rows) != 1 or rows[0]["code"] != code:
        raise PriceDataError(f"{code} 上市日期无法核对")
    return date.fromisoformat(rows[0]["ipoDate"])


def _nationwide_history(bs, code, days, cache, progress, seed):
    from .mainland import sina_window
    try:
        rows, fetched = _stock_history(bs, code, days, cache, progress, seed)
    except UnadjustedHistory as exc:
        if exc.latest != days[-1]:
            raise
        listed = _listing_date(bs, code)
    else:
        if rows[0].date == days[0]:
            return rows, fetched, "BaoStock", len(days)
        listed = _listing_date(bs, code)
        if rows[0].date == listed:
            return rows, fetched, "BaoStock", len(rows)
    rows, fetched = sina_window(code, days, listed, cache / "sina-hfq")
    return rows, fetched, "新浪财经", sum(d >= listed for d in days)


def _nationwide_inputs(directory, now, progress, staging):
    from .mainland import audit_row, beijing_history
    with _session() as bs:
        days = _calendar(bs, now)
        if days[-1] == now.date():
            check = bs.query_history_k_data_plus("sh.600000", "date,code", start_date=str(days[-1]),
                                                 end_date=str(days[-1]), frequency="d", adjustflag="3")
            if not list(_rows(check, ("date", "code"), "今日已入库日线")):
                days = _calendar(bs, now.replace(hour=14))
                progress(f"今日正式日线尚未入库，核验上一收盘日 {days[-1]}")
        day = days[-1]
        hs, statuses = _all_a_listing(bs, day)
    bj, bars, audit, downloaded = beijing_history(directory, days, progress)
    names = {**hs, **bj}
    progress(f"{day} 名单已核验：沪深 {len(hs)} 只、北交所 {len(bj)} 只，共 {len(names)} 只")
    cache = directory / ".market-cache"
    seed = directory.parent / "all_a" / ".market-cache" if directory.parent.name == "pools" else None
    with _session() as bs:
        for i, code in enumerate(sorted(hs, reverse=True), 1):
            rows, fetched, source, expected = _nationwide_history(bs, code, days, cache, progress, seed)
            row = audit_row(code, names[code], source, rows, day, expected)
            if bool(row["traded_on_signal_day"]) != (statuses[code] == "1"):
                raise PriceDataError(f"{code} {day} 行情与交易状态不符")
            bars.extend(rows)
            audit.append(row)
            downloaded += int(fetched)
            if i % 20 == 0 or i == len(hs):
                progress(f"{day} 已核对 {len(bj)+i}/{len(names)} 只，其中北交所 {len(bj)} 只")
    if {b.date for b in bars} != set(days):
        raise PriceDataError("全 A 股行情未覆盖筛选窗口内的全部交易日")
    write_csv(staging / "universe.csv", ("symbol", "name", "exchange", "source", "rows", "coverage_status", "traded_on_signal_day",
                                               "signal_date", "open_hfq", "high_hfq", "low_hfq", "close_hfq",
                                               "volume_shares"),
              sorted(audit, key=lambda r: r["symbol"]))
    return day, names, day, bars, downloaded


def _market_inputs(directory, now, progress, pool="hs300", staging=None):
    progress(f"正在核验交易日历和{POOL_NAMES[pool]}股票名单")
    if pool == "mainland_a":
        return _nationwide_inputs(directory, now, progress, staging)
    with _session() as bs:
        days = _calendar(bs, now)
        day = days[-1]
        members, stamp = _members(bs, days) if pool == "hs300" else _all_a_members(bs, day)
        progress(f"最近已收盘交易日 {day}，名单日期 {stamp}，共 {len(members)} 只")
        cache = directory / ".market-cache"
        bars, downloaded = [], 0
        calendar = set(days)
        excluded = {}
        for index, code in enumerate(sorted(members), 1):
            try:
                cached, fetched = _stock_history(bs, code, days, cache, progress)
            except UnadjustedHistory as exc:
                if pool != "all_a" or exc.latest != day:
                    raise
                excluded[code] = "截至信号日仅有未复权行情"
                downloaded += 1
            else:
                downloaded += int(fetched)
                bars.extend(cached)
            if index % 10 == 0 or index == len(members):
                progress(f"已核对 {index}/{len(members)} 只股票日线，本次下载 {downloaded} 只，"
                         f"仅未复权 {len(excluded)} 只")
        if {b.date for b in bars} != calendar or not any(b.volume > 0 for b in bars if b.date == day):
            raise PriceDataError("全池日线缺少交易日或最近一日无成交，无法发布。")
        write_csv(cache / "members.csv", ("symbol", "name"),
                  ({"symbol": code, "name": members[code]} for code in sorted(members)))
        if pool == "all_a":
            write_csv(cache / f"excluded-{day}.csv", ("symbol", "name", "reason"),
                      ({"symbol": c, "name": members[c], "reason": why} for c, why in excluded.items()))
    return day, members, stamp, bars, downloaded


def _screen(directory, day, members, bars, progress, *, prices_only=False):
    records = []
    counts = {}
    window = ScreeningWindow(bars, day)
    price_rank = window.rank("improved", TOP if prices_only else len(members))
    for strategy in STRATEGIES:
        progress(f"正在筛选 {strategy}")
        ranked = price_rank[:TOP] if strategy == "improved" else window.rank(strategy, TOP)
        records.extend({"strategy": strategy, "rank": i, "name": members[c.symbol], **asdict(c)}
                       for i, c in enumerate(ranked, 1))
        counts[strategy] = len(ranked)
    if prices_only:
        return records, counts
    progress(f"正在核对 {len(price_rank)} 只价格合格股票的行业和已披露财报")
    confirmed = []
    if price_rank:
        eligible = {c.symbol for c in price_rank}
        store = load_company_data(members, [day], directory / "company-cache", financial_symbols=eligible,
                                  filing_targets={(day, code) for code in eligible})
        picks, factors, _ = selections(window.sessions[-252:], day, store, TOP, ranked=price_rank)
        industry_known = sum(f["industry_pass"] is not None for f in factors.values())
        financial_known = sum(f["financial_pass"] is not None for f in factors.values())
        progress(f"行业条件可测 {industry_known}/{len(price_rank)}，财报可核查 {financial_known}/{len(price_rank)}")
        by_code = {c.symbol: c for c in price_rank}
        confirmed = [{"strategy": "confirmed", "rank": i, "name": members[code], **asdict(by_code[code]),
                      **factors[code]} for i, code in enumerate(picks["confirmed"], 1)]
    records.extend(confirmed)
    counts["confirmed"] = len(confirmed)
    return records, counts


def _publish(directory, staged, day, stamp, members, pool):
    universe = len(members)
    with closing(sqlite3.connect(staged)) as incoming, incoming:
        incoming.execute(RUN_TABLE)
        incoming.execute("CREATE TABLE market_pool (id INTEGER PRIMARY KEY CHECK(id=1), pool TEXT NOT NULL)")
        incoming.execute("INSERT INTO market_pool VALUES (1,?)", (pool,))
        incoming.execute("CREATE TABLE market_rosters (day TEXT PRIMARY KEY, csv BLOB NOT NULL, coverage TEXT NOT NULL)")
        if pool == "mainland_a":
            roster = staged.parent / "universe.csv"
            with roster.open(encoding="utf-8-sig", newline="") as handle:
                counts = dict(sh=0, sz=0, bj=0, traded=0)
                codes = set()
                for row in csv.DictReader(handle):
                    codes.add(row["symbol"])
                    counts[row["exchange"]] += 1
                    counts["traded"] += int(row["traded_on_signal_day"])
            if codes != set(members) or sum(counts[e] for e in ("sh", "sz", "bj")) != universe:
                raise PriceDataError("待发布名单与筛选股票池不一致")
            incoming.execute("INSERT INTO market_rosters VALUES (?,?,?)",
                             (str(day), roster.read_bytes(), json.dumps(counts)))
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
        for table in ("screens", "charts", "exports", "market_pool", "market_rosters"):
            if not db.execute("SELECT 1 FROM main.sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                schema = db.execute("SELECT sql FROM incoming.sqlite_master WHERE type='table' AND name=?",
                                    (table,)).fetchone()[0]
                db.execute(schema)
        db.execute(RUN_TABLE)
        db.execute("INSERT OR REPLACE INTO market_pool SELECT * FROM incoming.market_pool")
        db.execute("INSERT OR REPLACE INTO market_rosters SELECT * FROM incoming.market_rosters")
        db.execute("DELETE FROM charts WHERE EXISTS (SELECT 1 FROM incoming.screens AS s "
                   "WHERE s.day=charts.day AND s.strategy=charts.strategy)")
        db.execute("INSERT OR REPLACE INTO screens SELECT * FROM incoming.screens")
        db.execute("INSERT OR REPLACE INTO charts SELECT * FROM incoming.charts")
        db.execute("INSERT OR REPLACE INTO market_updates SELECT * FROM incoming.market_updates")


def run_market_update(directory, progress, *, pool="hs300"):
    """Run in a dedicated worker process. Only complete screens reach the dashboard."""
    if pool not in POOL_NAMES:
        raise ValueError(f"未知股票池：{pool}")
    directory = Path(directory).resolve()
    cache = directory / ".market-cache"
    cache.mkdir(parents=True, exist_ok=True)
    with _update_lock(cache), TemporaryDirectory(dir=cache) as staging:
        existing = snapshot_pool(directory)
        if existing and existing != pool:
            raise ValueError(f"此目录属于{POOL_NAMES[existing]}，无法写入{POOL_NAMES[pool]}结果")
        staged = Path(staging)
        now = datetime.now(SHANGHAI)
        previous_timeout = socket.getdefaulttimeout()
        socket.setdefaulttimeout(20)  # Includes the SDK's initial socket connect and login.
        try:
            for attempt in range(2):
                try:
                    day, members, stamp, bars, downloaded = _market_inputs(directory, now, progress, pool, staged)
                    break
                except _SessionError:
                    if attempt:
                        raise
                    progress("行情连接中断，正在重新登录并复用已校验的日线")
            records, counts = _screen(directory, day, members, bars, progress, prices_only=pool == "mainland_a")
        finally:
            socket.setdefaulttimeout(previous_timeout)
        progress("筛选完成，正在发布候选、股票名称和走势图")
        columns = list(dict.fromkeys(k for r in records for k in r)) or ["date", "strategy", "rank", "symbol"]
        store_screen(staged / "rows.csv", columns, records, day=day, strategies=counts, bars=bars)
        _publish(directory, staged / DATABASE, day, stamp, members, pool)
    quoted_size = len({b.symbol for b in bars})
    return {"date": str(day), "pool": pool, "members_as_of": str(stamp), "universe_size": len(members),
            "exchanges": {ex: sum(code.startswith(ex + ".") for code in members) for ex in ("sh", "sz", "bj")},
            "quoted_size": quoted_size, "excluded_count": len(members) - quoted_size,
            "counts": counts, "total_candidates": len(records), "downloaded": downloaded}
