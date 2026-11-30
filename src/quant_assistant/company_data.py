"""Point-in-time industry and earnings evidence for the Shanghai/Shenzhen stock pool."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import date, timedelta
from hashlib import sha256
from html import unescape
import json
from math import isfinite
from pathlib import Path
import re
import sqlite3
from time import sleep
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import unicodedata

from .market_time import shanghai_today
from .prices import _A_SHARE, _SessionError, _login, _rows, _session


_API = "https://datacenter-web.eastmoney.com/api/data/v1/get"
_SOURCES = {
    "定期报告": ("RPT_LICO_FN_CPD", "REPORTDATE", "SJLTZ"),
    "业绩快报": ("RPT_FCI_PERFORMANCEE", "REPORT_DATE", "JLRTBZCL"),
}
MAX_AGE = 200


@dataclass(frozen=True)
class Evidence:
    industry: str | None = None
    industry_date: date | None = None
    status: str = "missing"
    period: date | None = None
    published: date | None = None
    updated: date | None = None
    source: str | None = None
    parent_profit: float | None = None
    revenue_yoy: float | None = None
    profit_yoy: float | None = None
    url: str | None = None

    @property
    def improving(self) -> bool | None:
        if self.status != "ok":
            return None
        return self.parent_profit > 0 and self.revenue_yoy > 0 and self.profit_yoy > 0


class CompanyData:
    def __init__(self, industries, reports):
        self.industries = industries
        self.reports = reports
        self.originals = {}

    def asof(self, signal_date: date, symbol: str) -> Evidence:
        if (signal_date, symbol) in self.originals:
            return self.originals[signal_date, symbol]
        # A formal filing supersedes its same-period preliminary release.
        # Select using only disclosure dates, then inspect availability of that version.
        industry, stamp = self.industries[signal_date].get(symbol, (None, None))
        known = [r for r in self.reports[symbol] if r.published < signal_date]
        if not known:
            return Evidence(industry, stamp)
        chosen = max(known, key=lambda r: (r.period, r.source == "定期报告", r.published))
        table, period_key, growth_key = _SOURCES[chosen.source]
        fields = ",".join(("SECUCODE", period_key, "NOTICE_DATE", "UPDATE_DATE", "PARENT_NETPROFIT", "YSTZ", growth_key))
        code = f"{symbol[3:]}.{symbol[:2].upper()}"
        url = _API + "?" + urlencode(dict(reportName=table, columns=fields,
                                          filter=f"""(SECUCODE="{code}")({period_key}='{chosen.period}')"""))
        chosen = replace(chosen, url=url)
        status = chosen.status
        if (signal_date - chosen.period).days > MAX_AGE:
            status = "stale"
        elif chosen.updated is None:
            status = "incomplete"
        elif chosen.updated >= signal_date:
            status = "later_revision"
        if status != "ok":
            return replace(chosen, industry=industry, industry_date=stamp, status=status,
                           parent_profit=None, revenue_yoy=None, profit_yoy=None)
        return replace(chosen, industry=industry, industry_date=stamp)


def _day(value):
    return date.fromisoformat(value[:10]) if value else None


def _number(value, divisor=1):
    if value is None or value == "":
        return None
    n = float(value) / divisor
    if not isfinite(n):
        raise ValueError("财报返回非有限数值")
    return n


def _entry(raw):
    source, period, notice, update, profit, revenue_growth, profit_growth = raw
    period, notice, update = map(_day, (period, notice, update))
    if not period or not notice or period > notice:
        raise ValueError(f"财报缺少有效的报告期或公告日：{raw[:4]}")
    values = _number(profit), _number(revenue_growth, 100), _number(profit_growth, 100)
    status = "incomplete" if None in values or update is None else "ok"
    return Evidence(status=status, period=period, published=notice, updated=update,
                    source=source, parent_profit=values[0], revenue_yoy=values[1], profit_yoy=values[2])


def _read_json(query):
    url = _API + "?" + urlencode(query)
    for attempt in range(3):
        try:
            with urlopen(Request(url, headers={"User-Agent": "quant-assistant/0.1"}), timeout=30) as response:
                return json.load(response)
        except (URLError, TimeoutError, ConnectionError, json.JSONDecodeError):
            if attempt == 2:
                raise
            sleep(1 + attempt)


def _reports(codes, period):
    mapping = {f"{s[3:]}.{s[:2].upper()}": s for s in codes}
    filters = ",".join(f'"{v}"' for v in mapping)
    result = {s: [] for s in codes}
    for source, (name, period_key, growth_key) in _SOURCES.items():
        fields = ["SECUCODE", period_key, "NOTICE_DATE", "UPDATE_DATE", "PARENT_NETPROFIT", "YSTZ", growth_key]
        response = _read_json(dict(reportName=name, columns=",".join(fields),
                                   filter=f"(SECUCODE in ({filters}))({period_key}='{period}')",
                                   pageSize=500, sortColumns="SECUCODE", sortTypes="1", source="WEB", client="WEB"))
        if response.get("result") is None and response.get("message") == "返回数据为空":
            continue
        if response.get("success") is not True or not isinstance(response.get("result"), dict):
            raise ValueError(f"{name} {period} 请求失败：{response.get('message')}")
        body = response["result"]
        if body["pages"] != 1 or body["count"] != len(body["data"]):
            raise ValueError(f"{name} {period} 返回不完整")
        seen = set()
        for row in body["data"]:
            code = mapping[row["SECUCODE"]]
            if _day(row[period_key]) != period or code in seen:
                raise ValueError(f"{name} {period} {code} 返回报告期错误或重复记录")
            seen.add(code)
            raw = [source, *(row[k] for k in fields[1:])]
            _entry(raw)
            result[code].append(raw)
    return result


def _industry_snapshot(bs, day):
    for attempt in range(3):
        try:
            result = {}
            rows = _rows(bs.query_stock_industry(date=day.isoformat()),
                         ("code", "updateDate", "industry", "industryClassification"), "历史行业")
            for row in rows:
                symbol = row["code"]
                if not _A_SHARE.fullmatch(symbol):
                    continue
                stamp = _day(row["updateDate"])
                if stamp is None or stamp > day or symbol in result:
                    raise ValueError(f"{symbol} 在 {day} 的行业快照有误")
                industry, classification = row["industry"].strip(), row["industryClassification"].strip()
                key = f"{classification} · {industry}" if industry and classification else None
                result[symbol] = (key, str(stamp))
            if not result:
                raise ValueError(f"{day} 未返回股票行业快照")
            return result
        except (_SessionError, OSError):
            if attempt == 2:
                raise
            _login(bs, "重新登录")


def _periods(days):
    periods = set()
    for day in days:
        oldest = day - timedelta(days=MAX_AGE + 92)
        for year in range(oldest.year, day.year + 1):
            for month, last in ((3, 31), (6, 30), (9, 30), (12, 31)):
                period = date(year, month, last)
                # Keep one additional period to distinguish stale from absent evidence.
                if oldest <= period < day:
                    periods.add(period)
    return sorted(periods)


_ARCHIVE = "https://vip.stock.finance.sina.com.cn"
_KINDS = {3: ("yjdbg", r"(?:第一|一|1)季度"), 6: ("zqbg", r"(?:半年度|中期)"),
          9: ("sjdbg", r"(?:第三|三|3)季度"), 12: ("ndbg", r"年度")}


def _html(url):
    for attempt in range(3):
        try:
            with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=20) as response:
                raw = response.read()
            encoding = "utf-8" if b"charset=utf-8" in raw[:2000].lower() else "gb18030"
            return raw.decode(encoding, errors="replace")
        except (URLError, TimeoutError, ConnectionError):
            if attempt == 2:
                raise
            sleep(1 + attempt)


def _normal(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", unescape(re.sub("<[^>]+>", "", text))))


def _catalog(symbol, kind, since):
    records = []
    for page in range(1, 101):
        path = f"/corp/go.php/vCB_AllBulletin/stockid/{symbol[3:]}.phtml?ftype={kind}&Page={page}"
        html = _html(_ARCHIVE + path)
        if f"({symbol[3:]})" not in html or "</html>" not in html.lower():
            raise ValueError(f"{symbol} 公告列表未完整返回")
        hits = re.findall(r"""(\d{4}-\d\d-\d\d)&nbsp;\s*<a\b[^>]*?href=['"](/corp/view/vCB_AllBulletinDetail\.php\?[^'"]+)['"][^>]*>(.*?)</a>""",
                          html, re.I | re.S)
        if page > 1 and hits and list(hits[0]) in records:
            raise ValueError("公告目录分页重复")
        records.extend([stamp, unescape(path), _normal(title)] for stamp, path, title in hits)
        if not hits or min(h[0] for h in hits) <= str(since) or "下一页</a>" not in html:
            return records
    raise ValueError(f"{symbol} 历史公告列表超出可核查范围")


def _document_id(base, day, listings, corrections):
    # Earlier/later filings can have different filenames. Match the issuer's report year/type.
    year = base.period.year
    kind = _KINDS[base.period.month][1]
    pattern = rf"{year}年?(?:度)?{kind}报告|{year}年报" if base.period.month == 12 else rf"{year}年?{kind}报告"
    candidates = {}
    for correction, records in ((True, corrections), (False, listings)):
        for stamp, path, title in records:
            if not str(base.published) <= stamp < str(day) or not re.search(pattern, title):
                continue
            if any(word in title for word in ("英文", "取消", "致歉", "提示性", "审计报告")):
                continue
            if "摘要" in title and not (correction and re.search("报告(?:及|和|与).*摘要", title)):
                continue
            # When only a correction notice is available, its effects cannot be reconstructed safely.
            standalone = correction or bool(re.search("关于|更正公告|修正公告|补充公告", title))
            candidates[path] = (stamp, path, standalone, bool(re.search("修订|更正|修正|更新", title)))
    if not candidates or not any(r[0] == str(base.published) for r in candidates.values()):
        return None
    newest = max(r[0] for r in candidates.values())
    latest = [r for r in candidates.values() if r[0] == newest]
    full = [r for r in latest if not r[2]]
    if len(latest) > 1:
        full = [r for r in full if r[3]]
    if len(full) != 1:
        return None
    return _ARCHIVE + full[0][1], newest


def _income(html, period):
    """Read current and comparator from the original consolidated income statement."""
    headings = list(re.finditer(r"合并(?:年初[到至]报告期末)?利润表", html))
    year = str(period.year)
    for heading in headings:
        section = html[heading.end():heading.end() + 120_000]
        section = re.split(r"母公司利润表|合并(?:年初[到至]报告期末)?利润表|合并现金流量表|母公司现金流量表", section, maxsplit=1)[0]
        first = section.lower().find("<tr")
        if not 0 <= first < 3500:
            continue
        intro = _normal(html[max(0, heading.start() - 125):heading.start()] + section[:first])
        unit = re.search(r"单位[:：]?(?:人民币)?(百万元|万元|千元|元)", intro)
        if not unit:
            continue
        multiplier = {"元": 1, "千元": 1000, "万元": 10000, "百万元": 1000000}[unit[1]]
        revenue = parent = None
        header = False
        for idx, row in enumerate(re.finditer(r"<tr\b[^>]*>(.*?)</tr>", section, re.S | re.I)):
            cells = [_normal(cell) for cell in re.findall(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", row[1], re.S | re.I)]
            if len(cells) not in (3, 4):
                continue
            cur, previous = cells[-2:]
            if cells[0] == "项目" and ((year in cur and str(period.year - 1) in previous)
                                       or ("本期" in cur and re.search("上期|上年同期", previous))):
                if period.month == 9:
                    heading_text = _normal(heading[0] + section[:first]) + cur
                    ytd = re.search(r"年初[到至]报告期末|前(?:三|3)季度|1月?(?:1日)?[—–~～至到-]+(?:\d{4}年)?9月", heading_text)
                    if not ytd or re.search(r"7月?(?:1日)?[—–~～至到-]+(?:\d{4}年)?9月|本季度", heading_text):
                        break
                header = True
            if not header:
                if idx > 8:
                    break
                continue
            label = re.sub(r"^(?:[一二三四五六七八九十]+[、.．]|[（(]?[1-9][)）.、])", "", cells[0])
            is_revenue = label in ("营业总收入", "营业收入")
            is_profit = re.match(r"归属(?:于)?母公司(?:所有者|股东)(?:的)?净利润", label)
            if not (is_revenue or is_profit):
                continue
            try:
                pair = tuple(float(x.replace(",", "")) for x in (cur, previous))
            except ValueError:
                break
            if not all(isfinite(x) for x in pair):
                break
            if is_revenue and revenue is None:
                revenue = pair
            if is_profit:
                parent = pair
                break
        if revenue and parent and revenue[1] and parent[1]:
            return [parent[0] * multiplier, (revenue[0] - revenue[1]) / abs(revenue[1]),
                    (parent[0] - parent[1]) / abs(parent[1])]
    return None


def _document(job):
    symbol, period, url, stamp = job
    html = _html(url)
    title = re.search(r"<title>(.*?)</title>", html, re.S | re.I)
    if not title or f"({symbol[3:]})" not in title[1] or "</html>" not in html.lower():
        raise ValueError(f"公告正文未完整返回：{url}")
    if not re.search(rf"公告日期\s*[:：]\s*{stamp}\b", html):
        raise ValueError(f"公告原文与目录披露日不一致：{url}")
    return {"metrics": _income(html, period), "url": url, "date": stamp,
            "sha256": sha256(html.encode()).hexdigest()}


def _enable_wal(db):
    # Concurrent historical scans may read while another process commits a snapshot.
    # The one-time transition of an existing rollback-journal DB requires an exclusive lock.
    for attempt in range(3):
        try:
            if db.execute("PRAGMA journal_mode").fetchone()[0] == "wal":
                break
            if db.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
                raise sqlite3.OperationalError("无法为本地财报缓存启用 WAL")
            break
        except sqlite3.OperationalError as exc:
            if attempt == 2 or "locked" not in str(exc).lower():
                raise
            sleep(attempt + 1)
    db.execute("PRAGMA busy_timeout=45000")


def _recover_originals(db, data, targets, checked):
    gaps = {}
    for day, code in targets:
        base = data.asof(day, code)
        if base.source == "定期报告" and base.status in ("later_revision", "incomplete"):
            gaps[day, code] = base
    if not gaps:
        return
    db.execute("CREATE TABLE IF NOT EXISTS archives(key TEXT PRIMARY KEY, rows TEXT NOT NULL)")

    def collect(jobs, worker):
        # Main thread owns SQLite. Each complete read is reusable across callers and retries.
        values, pending = {}, []
        for key, job in jobs.items():
            row = db.execute("SELECT rows FROM archives WHERE key=?", (key,)).fetchone()
            if row is None:
                pending.append((key, job))
            else:
                values[key] = json.loads(row[0])
        with ThreadPoolExecutor(max_workers=4) as workers:
            futures = {key: workers.submit(worker, job) for key, job in pending}
            for key, future in futures.items():
                value = future.result()
                serialized = json.dumps(value, ensure_ascii=False)
                with db:
                    db.execute("INSERT OR REPLACE INTO archives VALUES(?,?)", (key, serialized))
                values[key] = value
        return values

    start = min(item.published for item in gaps.values())
    # Query down to January of the earliest year needed. Catalogs are dated for future refresh.
    since = date(start.year, 1, 1)
    latest_signal = max(day for day, _ in gaps)
    available = {}
    for (key,) in db.execute("SELECT key FROM archives WHERE key LIKE 'list:%' ORDER BY key"):
        _, fetched, start_year, code, kind = key.split(":")
        if _day(fetched) >= latest_signal and int(start_year) <= since.year:
            available[code, kind] = key

    def catalog_key(code, kind):
        return available.get((code, kind), f"list:{checked}:{since.year}:{code}:{kind}")

    jobs = {}
    for (_, code), item in gaps.items():
        for kind in (_KINDS[item.period.month][0], "gzbc"):
            jobs[catalog_key(code, kind)] = (code, kind, since)
    lists = collect(jobs, lambda job: _catalog(*job))
    jobs, chosen = {}, {}
    for (day, code), base in gaps.items():
        full = lists[catalog_key(code, _KINDS[base.period.month][0])]
        correction = lists[catalog_key(code, "gzbc")]
        version = _document_id(base, day, full, correction)
        if version:
            url, stamp = version
            key = "doc:v2:" + url
            jobs[key] = code, base.period, url, stamp
            chosen[day, code] = key
    originals = collect(jobs, _document)
    for target, key in chosen.items():
        original = originals[key]
        metrics = original["metrics"]
        data.originals[target] = replace(gaps[target], source="定期报告原文", url=original["url"],
                                         updated=_day(original["date"]), status="ok" if metrics else "incomplete",
                                         parent_profit=metrics[0] if metrics else None,
                                         revenue_yoy=metrics[1] if metrics else None,
                                         profit_yoy=metrics[2] if metrics else None)


def load_company_data(symbols, signal_dates, cache_dir: Path, *, industries_required=True,
                      filing_targets=None, financial_symbols=None) -> CompanyData:
    """Collect historical industry snapshots and both filings for each symbol/quarter.

    Successful empty report responses are cached. Transport or protocol errors raise
    and leave that batch retryable. Existing snapshots support an offline replay.
    Pass (signal_date, symbol) pairs in filing_targets to recover original filings.
    financial_symbols can restrict filing requests while retaining all industry peers.
    """
    codes = sorted(set(symbols))
    financial_codes = codes if financial_symbols is None else sorted(set(financial_symbols))
    if not set(financial_codes) <= set(codes):
        raise ValueError("财报目标必须来自当前股票池")
    days = sorted(set(signal_dates))
    checked = shanghai_today()
    if not codes or not days or days[-1] > checked or any(not _A_SHARE.fullmatch(s) for s in codes):
        raise ValueError("请提供沪深 A 股代码及不晚于今天的信号日期")
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    industries, reports = {}, {s: [] for s in codes}
    with closing(sqlite3.connect(cache_dir / "company-v1.sqlite", timeout=15)) as db:
        _enable_wal(db)
        db.execute("CREATE TABLE IF NOT EXISTS industries(day TEXT PRIMARY KEY, rows TEXT NOT NULL)")
        db.execute("""CREATE TABLE IF NOT EXISTS reports(period TEXT, symbol TEXT, checked TEXT NOT NULL,
                      rows TEXT NOT NULL, PRIMARY KEY(period,symbol))""")
        missing = []
        for day in days:
            if not industries_required:
                industries[day] = {}
                continue
            saved = db.execute("SELECT rows FROM industries WHERE day=?", (str(day),)).fetchone()
            if saved is None:
                missing.append(day)
            else:
                industries[day] = json.loads(saved[0])
        if missing:
            with _session() as bs:
                for day in missing:
                    snapshot = _industry_snapshot(bs, day)
                    serialized = json.dumps(snapshot, ensure_ascii=False)
                    with db:
                        db.execute("INSERT OR REPLACE INTO industries VALUES(?,?)",
                                   (str(day), serialized))
                    industries[day] = snapshot
        for day, snapshot in industries.items():
            industries[day] = {s: (snapshot[s][0], _day(snapshot[s][1])) for s in codes if s in snapshot}
        for period in _periods(days):
            cached = dict(db.execute("SELECT symbol,rows FROM reports WHERE period=? AND checked>=?",
                                     (str(period), str(days[-1]))))
            pending = [s for s in financial_codes if s not in cached]
            for offset in range(0, len(pending), 50):
                batch = _reports(pending[offset:offset + 50], period)
                encoded = {s: json.dumps(rows, ensure_ascii=False) for s, rows in batch.items()}
                with db:
                    db.executemany("INSERT OR REPLACE INTO reports VALUES(?,?,?,?)",
                                   ((str(period), s, checked.isoformat(), rows) for s, rows in encoded.items()))
                cached.update(encoded)
            for s in financial_codes:
                reports[s].extend(_entry(raw) for raw in json.loads(cached[s]))
        data = CompanyData(industries, reports)
        if filing_targets:
            _recover_originals(db, data, set(filing_targets), checked)
    return data
