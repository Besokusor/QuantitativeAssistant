"""Point-in-time Beijing Stock Exchange membership and adjusted daily trade history."""

from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from http.client import HTTPException
from http.cookiejar import CookieJar
import json
from math import isfinite
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, Request, build_opener, urlopen

from .prices import PriceDataError
from .signals import Bar


BSE = "https://www.bse.cn"


def _exchange_post(opener, path, **params):
    with opener.open(BSE + path, urlencode(params).encode(), timeout=15) as response:
        body = response.read().decode("utf-8").strip()
    if not body.startswith("null(") or not body.endswith(")"):
        raise PriceDataError("北交所未返回预期的数据格式")
    result = json.loads(body[5:-1])
    if not isinstance(result, list):
        raise PriceDataError("北交所返回格式异常")
    return result


def _beijing_members(day):
    opener = build_opener(HTTPCookieProcessor(CookieJar()))
    opener.addheaders = [("User-Agent", "Mozilla/5.0"), ("Referer", BSE + "/nq/listedcompany.html")]
    with opener.open(BSE + "/nq/listedcompany.html", timeout=15) as landing:
        landing.read()
    stamp = day.strftime("%Y%m%d")
    stats = [r for r in _exchange_post(opener, "/marketStatController/dailyReport.do", HQJSRQ=stamp)
             if r.get("rq") == stamp and r.get("xxzrlx") == "B"]
    if len(stats) != 1:
        raise PriceDataError(f"北交所尚无 {day} 的正式日统计，请稍后重试。")
    listed, traded = int(stats[0]["gpgsjs"]), int(stats[0]["hqcjzs"])
    if not 0 < traded <= listed:
        raise PriceDataError(f"{day} 北交所上市或成交家数异常")
    names, listing_days, snapshots = {}, {}, set()
    number = 0
    while True:
        response = _exchange_post(opener, "/nqxxController/nqxxCnzq.do", page=number, typejb="T",
                                  **{"xxfcbj[]": "2"}, xxzqdm="", sortfield="xxzqdm", sorttype="asc")
        if len(response) != 1 or response[0].get("number") != number or not response[0].get("content"):
            raise PriceDataError("北交所股票名单分页不完整")
        page = response[0]
        for r in page["content"]:
            code = r["xxzqdm"]
            if (not code.isascii() or not code.isdigit() or len(code) != 6 or not code.startswith("920")
                    or r["xxfcbj"] != "2" or not r["xxzqjc"].strip()):
                raise PriceDataError(f"北交所名单含无法核对的代码 {code}")
            symbol = "bj." + code
            if symbol in names:
                raise PriceDataError(f"北交所名单重复 {symbol}")
            names[symbol] = r["xxzqjc"].strip()
            listing_days[symbol] = datetime.strptime(r["fxssrq"], "%Y%m%d").date()
            snapshots.add(datetime.strptime(r["xxjsrq"], "%Y%m%d").date())
        if page["lastPage"]:
            if len(names) != page["totalElements"] or number + 1 != page["totalPages"]:
                raise PriceDataError("北交所股票名单总数与分页不符")
            break
        number += 1
        if number >= page["totalPages"]:
            raise PriceDataError("北交所股票名单末页缺失")
    dated = {s: n for s, n in names.items() if listing_days[s] <= day}
    if len(snapshots) != 1 or min(snapshots) < day or len(dated) != listed:
        raise PriceDataError(f"截至 {day} 的北交所可核名单 {len(dated)} 家，交易所日统计 {listed} 家。")
    return dated, listing_days, traded


def _sina_response(url):
    request = Request(url, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/"})
    for attempt in range(3):
        try:
            with urlopen(request, timeout=12) as response:
                return response.read().decode("utf-8")
        except HTTPError as exc:
            if exc.code < 500 or attempt == 2:
                raise PriceDataError(f"新浪行情请求失败（HTTP {exc.code}）") from exc
        except (HTTPException, URLError, OSError) as exc:
            if attempt == 2:
                raise PriceDataError("新浪行情未返回有效响应，请稍后重试") from exc
        sleep(attempt + 1)


def _adjusted_bars(symbol, prices, factors, days, listed):
    prefix = "var " + symbol.replace(".", "") + "hfq="
    if not factors.startswith(prefix) or not isinstance(prices, list) or not prices:
        raise PriceDataError(f"{symbol} 未获得可核对的日线或复权因子")
    payload, _ = json.JSONDecoder().raw_decode(factors[len(prefix):])
    events = {date.fromisoformat(r["d"]): float(r["f"]) for r in payload["data"]}
    if (not events or len(events) != payload["total"] or len(events) != len(payload["data"])
            or not all(isfinite(v) and v > 0 for v in events.values())):
        raise PriceDataError(f"{symbol} 后复权因子不完整")
    calendar = set(days)
    cutoffs = sorted(events)
    bars = []
    previous = None
    for r in prices:
        day = date.fromisoformat(r["day"])
        if previous is not None and day <= previous:
            raise PriceDataError(f"{symbol} 原始日线重复或乱序")
        previous = day
        if day < max(listed, days[0]) or day > days[-1]:
            continue
        idx = bisect_right(cutoffs, day) - 1
        if idx < 0 or day not in calendar:
            raise PriceDataError(f"{symbol} {day} 缺少当日有效因子或不在交易日历内")
        factor = events[cutoffs[idx]]
        opening, high, low, close = (float(r[k]) * factor for k in ("open", "high", "low", "close"))
        volume = float(r["volume"])
        if (not all(map(isfinite, (opening, high, low, close, volume)))
                or not (0 < low <= opening <= high and low <= close <= high) or volume < 0):
            raise PriceDataError(f"{symbol} {day} 行情异常")
        bars.append(Bar(day, symbol, opening, high, low, close, volume))
    return bars


def _reference_sessions(symbol, start, end):
    # Request a preceding month so an already-listed stock has an anchor before
    # the first session, even if it was suspended when the screening window began.
    code = "cn_" + symbol.split(".")[1]
    query = urlencode(dict(code=code, start=(start - timedelta(days=45)).strftime("%Y%m%d"),
                           end=end.strftime("%Y%m%d"), stat=0, order="A", period="d", rt="json"))
    try:
        request = Request("https://q.stock.sohu.com/hisHq?" + query, headers={"User-Agent": "Mozilla/5.0"})
        with urlopen(request, timeout=12) as response:
            result, = json.loads(response.read().decode("gb18030"))
        if result["status"] != 0 or result["code"] != code:
            raise ValueError("证券标识不符")
        daily = {}
        for row in result["hq"]:
            day = date.fromisoformat(row[0])
            volume, amount = float(row[7]), float(row[8])
            if day in daily or day > end or not all(isfinite(v) and v >= 0 for v in (volume, amount)):
                raise ValueError("日期或成交量异常")
            daily[day] = volume > 0 or amount > 0
        if not daily or min(daily) > start:
            raise ValueError("缺少回看窗口起点")
        return sorted(str(d) for d, traded in daily.items() if traded and start <= d)
    except (HTTPException, OSError, ValueError, TypeError, KeyError, IndexError) as exc:
        raise PriceDataError(f"{symbol} 日线存在缺口，未能用搜狐历史成交日期核验：{exc}") from exc


def _verify_window(symbol, bars, days, listed, reference):
    expected = {d for d in days if d >= listed}
    if not expected:
        raise PriceDataError(f"{symbol} 在筛选日尚未上市")
    if {b.date for b in bars} == expected:
        return None
    if reference is None:
        reference = _reference_sessions(symbol, min(expected), days[-1])
    if reference != [str(b.date) for b in bars if b.volume > 0]:
        raise PriceDataError(f"{symbol} 新浪日线与搜狐历史成交日期不一致，行情缺口无法核验")
    return reference


def sina_window(symbol, days, listed, cache):
    path = cache / (symbol + ".json")
    key = [str(days[0]), str(days[-1]), symbol, str(listed)]
    if path.is_file():
        try:
            saved = json.loads(path.read_bytes())
            if saved["key"] == key:
                bars = _adjusted_bars(symbol, saved["prices"], saved["factors"], days, listed)
                reference = _verify_window(symbol, bars, days, listed, saved.get("sohu_sessions"))
                if reference is not None and saved.get("sohu_sessions") is None:
                    _save_window(path, key, saved["prices"], saved["factors"], reference)
                return bars, False
        except (KeyError, TypeError, ValueError, PriceDataError):
            pass
    ticker = symbol.replace(".", "")
    try:
        prices = json.loads(_sina_response("https://quotes.sina.cn/cn/api/json_v2.php/"
                                           "CN_MarketDataService.getKLineData?" +
                                           urlencode(dict(symbol=ticker, scale=240, ma="no", datalen=400))))
        factors = _sina_response(f"https://finance.sina.com.cn/realstock/company/{ticker}/hfq.js")
        bars = _adjusted_bars(symbol, prices, factors, days, listed)
        reference = _verify_window(symbol, bars, days, listed, None)
    except (ValueError, KeyError, TypeError, PriceDataError) as exc:
        raise PriceDataError(f"{symbol} 日线核验失败：{exc}") from exc
    _save_window(path, key, prices, factors, reference)
    return bars, True


def _save_window(path, key, prices, factors, reference):
    temp = None
    try:
        with NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as handle:
            temp = Path(handle.name)
            json.dump({"key": key, "prices": prices, "factors": factors, "sohu_sessions": reference},
                      handle, separators=(",", ":"))
        temp.replace(path)
    finally:
        if temp:
            temp.unlink(missing_ok=True)


def beijing_history(directory, days, progress):
    day = days[-1]
    names, listed, expected = _beijing_members(day)
    cache = directory / ".market-cache" / "sina-hfq"
    cache.mkdir(parents=True, exist_ok=True)
    codes = sorted(names)
    combined, audit = [], []
    downloaded = traded = 0
    with ThreadPoolExecutor(max_workers=3) as workers:
        for offset in range(0, len(codes), 20):
            batch = codes[offset:offset + 20]
            futures = [workers.submit(sina_window, s, days, listed[s], cache) for s in batch]
            for code, future in zip(batch, futures):
                bars, fetched = future.result()
                active = bool(bars and bars[-1].date == day and bars[-1].volume > 0)
                traded += int(active)
                downloaded += int(fetched)
                combined.extend(bars)
                audit.append(audit_row(code, names[code], "新浪财经", bars, day,
                                       expected=sum(d >= listed[code] for d in days)))
            progress(f"{day} 北交所已核对 {offset + len(batch)}/{len(codes)} 只股票的后复权日线")
    if traded != expected:
        for row in audit:
            if not row["traded_on_signal_day"]:
                (cache / (row["symbol"] + ".json")).unlink(missing_ok=True)
        raise PriceDataError(f"{day} 北交所行情有成交 {traded} 家，交易所公布 {expected} 家，请稍后重试")
    return names, combined, audit, downloaded


def audit_row(code, name, source, bars, day, expected=None):
    latest = bars[-1] if bars and bars[-1].date == day and bars[-1].volume > 0 else None
    coverage = "上市期间窗口完整"
    if expected is not None and len(bars) < expected:
        coverage = f"{expected - len(bars)} 个无日线交易日已与搜狐成交日期核对"
    return dict(symbol=code, name=name, exchange=code[:2], source=source, rows=len(bars),
                coverage_status=coverage,
                traded_on_signal_day=int(latest is not None), signal_date=day,
                open_hfq=latest.open if latest else None, high_hfq=latest.high if latest else None,
                low_hfq=latest.low if latest else None, close_hfq=latest.close if latest else None,
                volume_shares=latest.volume if latest else 0)
