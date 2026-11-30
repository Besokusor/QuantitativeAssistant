"""On-demand, unadjusted CNY quotes from Tencent or an explicitly configured Tushare account."""

from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta, time
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from http.client import HTTPException
import json
from math import isfinite
import os
import re
from threading import Lock
from time import monotonic
from urllib.request import Request, urlopen

from .market_time import SHANGHAI


class QuoteUnavailable(RuntimeError):
    """No usable provider quote is available."""


_SYMBOL = re.compile(r"(?:sh\.6[0-9]{5}|sz\.(?:00|30)[0-9]{4}|bj\.920[0-9]{3})")
_MARKETS = {"sh": "1", "sz": "51", "bj": "62"}
_TYPES = {"sh": {"GP-A", "GP-A-KCB"}, "sz": {"GP-A", "GP-A-CYB"}, "bj": {"GP", "GP-A"}}
_RT_FIELDS = "ts_code,name,trade_time,pre_close,open,high,low,close,vol,amount".split(",")
_TTL = 10
_FALLBACK_SECONDS = 1800


def _read_response(request):
    with urlopen(request, timeout=5) as response:
        payload = response.read(16385)
    if len(payload) > 16384:
        raise QuoteUnavailable("行情响应超过预期大小")
    return payload


def _download(symbol):
    query = symbol.replace(".", "")
    request = Request("https://qt.gtimg.cn/q=" + query, headers={
        "Referer": "https://gu.qq.com/", "User-Agent": "QuantitativeAssistant/1.0",
    })
    return _read_response(request).decode("gb18030")


def _number(value):
    number = Decimal(str(value))
    if not number.is_finite() or not isfinite(float(number)):
        raise ValueError("行情包含非有限数值")
    return number


def _parse(symbol, payload, now):
    market, code = symbol.split(".")
    match = re.fullmatch(r'v_([a-z0-9]+)="([^"\r\n]*)";', payload.strip())
    if not match or match[1] != market + code:
        raise QuoteUnavailable("供应商未返回该代码的报价")
    row = match[2].split("~")
    if (len(row) < 83 or row[0] != _MARKETS[market] or row[2] != code or not row[1].strip()
            or row[61] not in _TYPES[market] or row[82] != "CNY"):
        raise QuoteUnavailable("报价的市场、证券类别、代码或币种无法核验")
    stamp = datetime.strptime(row[30], "%Y%m%d%H%M%S").replace(tzinfo=SHANGHAI)
    if len(row[30]) != 14:
        raise QuoteUnavailable("供应商报价时间异常")

    price, previous, opening, high, low = (_number(row[i]) for i in (3, 4, 5, 33, 34))
    volume = _number(row[36])
    # Field 35 carries price/volume/turnover in yuan. Field 37 is in 10,000 yuan.
    traded_price, traded_volume, amount = map(_number, row[35].split("/"))
    if volume != int(volume) or traded_price != price or traded_volume != volume:
        raise QuoteUnavailable("报价中的成交数据不一致")
    # Tencent reports STAR Market volume in shares and other A-share volume in lots.
    lots = volume / 100 if row[61] == "GP-A-KCB" else volume
    return _quote(symbol, row[1].strip(), "腾讯自选股", stamp, now, price, previous, opening, high, low, lots, amount)


def _quote(symbol, name, source, stamp, now, price, previous, opening, high, low, lots, amount):
    if stamp > now + timedelta(seconds=60):
        raise QuoteUnavailable("供应商报价时间异常")
    if min(price, previous, opening, high, low, lots, amount) < 0:
        raise QuoteUnavailable("报价包含负价格、成交量或成交额")
    traded = amount > 0
    if traded:
        if not 0 < low <= price <= high or not low <= opening <= high:
            raise QuoteUnavailable("最新价与日内价格区间不一致")
        if lots >= 10 and not low * (lots - 1) * 100 <= amount <= high * (lots + 1) * 100:
            raise QuoteUnavailable("成交量单位与成交额、日内价格区间不符")
    elif lots:
        raise QuoteUnavailable("成交量与成交额不一致")
    change = price - previous if traded and previous else None
    pct = None
    if change is not None:
        pct = (change * 100 / previous).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return {
        "symbol": symbol, "name": name, "source": source, "as_of": stamp.isoformat(),
        "fetched_at": now.isoformat(timespec="seconds"), "price": float(price) if traded else None,
        "previous_close": float(previous) if previous else None, "change": float(change) if change is not None else None,
        "change_pct": float(pct) if pct is not None else None, "open": float(opening) if traded else None,
        "high": float(high) if traded else None, "low": float(low) if traded else None,
        "volume_lots": float(lots), "turnover_yuan": float(amount),
    }


def _tushare_quote(symbol):
    token = os.environ.get("TUSHARE_TOKEN", "").strip()
    if not token:
        raise QuoteUnavailable("已选择 Tushare Pro，请在看板服务进程设置 TUSHARE_TOKEN 并开通 A股日线RT 权限")
    market, code = symbol.split(".")
    ts_code = f"{code}.{market.upper()}"
    query = {"api_name": "rt_k", "token": token, "params": {"ts_code": ts_code}, "fields": ",".join(_RT_FIELDS)}
    request = Request("https://api.tushare.pro", data=json.dumps(query).encode(), method="POST",
                      headers={"Content-Type": "application/json", "Accept": "application/json"})
    reply = json.loads(_read_response(request), parse_float=Decimal)
    if not isinstance(reply, dict) or type(reply.get("code")) is not int:
        raise QuoteUnavailable("Tushare Pro 返回格式异常")
    if reply["code"] in (2002, 40101):
        raise QuoteUnavailable("Tushare Pro 凭证或权限不足，请核查 TUSHARE_TOKEN 和 A股日线RT 权限")
    if reply["code"] != 0:
        # An upstream error message can repeat request parameters. Expose only its numeric code.
        raise QuoteUnavailable(f"Tushare Pro 未返回报价（错误码 {reply['code']}）")
    data = reply.get("data")
    if not isinstance(data, dict):
        raise QuoteUnavailable("Tushare Pro 没有返回日线数据")
    fields, items = data.get("fields"), data.get("items")
    if (not isinstance(fields, list) or not all(isinstance(f, str) for f in fields)
            or len(fields) != len(set(fields)) or not set(_RT_FIELDS).issubset(fields)
            or not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], list)
            or len(items[0]) != len(fields)):
        raise QuoteUnavailable("Tushare Pro 单股报价缺失或字段不完整")
    row = dict(zip(fields, items[0]))
    if row["ts_code"] != ts_code or not isinstance(row["name"], str) or not row["name"].strip():
        raise QuoteUnavailable("Tushare Pro 报价的证券身份无法核验")
    value = row["trade_time"]
    if not isinstance(value, str):
        raise QuoteUnavailable("Tushare Pro 缺少带日期的交易时间")
    if re.fullmatch(r"[0-9]{14}", value):
        stamp = datetime.strptime(value, "%Y%m%d%H%M%S")
    elif re.match(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}:[0-9]{2}", value):
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    else:
        raise QuoteUnavailable("Tushare Pro 缺少带日期的交易时间")
    stamp = stamp.astimezone(SHANGHAI) if stamp.tzinfo else stamp.replace(tzinfo=SHANGHAI)
    volume = _number(row["vol"])
    if volume != int(volume):
        raise QuoteUnavailable("Tushare Pro 成交股数有误")
    return _quote(symbol, row["name"].strip(), "Tushare Pro rt_k", stamp, datetime.now(SHANGHAI),
                  *(_number(row[k]) for k in ("close", "pre_close", "open", "high", "low")),
                  volume / 100, _number(row["amount"]))


def _present(quote, now, failure):
    stamp = datetime.fromisoformat(quote["as_of"])
    notes = []
    if failure:
        notes.append("刷新失败，显示上次成功查询的报价")
    if stamp.date() < now.date():
        notes.append("报价来自较早日期")
    elif now.weekday() < 5 and now.time() >= time(9, 30):
        # A lunch break or the end of the trading day does not age a closing quote.
        reference = min(now, now.replace(hour=15, minute=0, second=0, microsecond=0))
        if time(11, 30) <= now.time() < time(13):
            reference = now.replace(hour=11, minute=30, second=0, microsecond=0)
        if reference - stamp > timedelta(minutes=2):
            notes.append("行情时间较早，请核对报价时间")
    stale = bool(notes)
    if quote["price"] is None:
        notes.append("该行情快照暂无成交")
    return {**quote, "stale": stale, "note": "；".join(notes)}


@dataclass
class _Entry:
    quote: dict | None
    last_success: float
    checked: float
    failure: str


class QuoteService:
    """Share one instance between HTTP handlers. Each request discloses only one symbol."""

    def __init__(self):
        self._source = os.environ.get("QUANT_QUOTE_SOURCE", "").strip().lower() or "tencent"
        self._cache = OrderedDict()
        self._lock = Lock()
        self._downloads = [Lock() for _ in range(32)]

    def get(self, symbol):
        if not isinstance(symbol, str) or not _SYMBOL.fullmatch(symbol.strip().lower()):
            raise ValueError("请使用沪深北股票代码，如 sh.600519、sz.000001 或 bj.920001")
        symbol = symbol.strip().lower()
        with self._downloads[hash(symbol) % len(self._downloads)]:
            with self._lock:
                entry = self._cache.get(symbol)
                if entry:
                    self._cache.move_to_end(symbol)
            if not entry or monotonic() - entry.checked >= _TTL:
                try:
                    if self._source == "tencent":
                        payload = _download(symbol)
                        quote = _parse(symbol, payload, datetime.now(SHANGHAI))
                    elif self._source == "tushare":
                        quote = _tushare_quote(symbol)
                    else:
                        raise QuoteUnavailable("QUANT_QUOTE_SOURCE 支持 tencent 和 tushare")
                    if entry and entry.quote and quote["as_of"] < entry.quote["as_of"]:
                        raise QuoteUnavailable("供应商报价时间早于上次返回的时间")
                    checked = monotonic()
                    entry = _Entry(quote, checked, checked, "")
                except (OSError, HTTPException, ValueError, InvalidOperation, QuoteUnavailable) as exc:
                    checked = monotonic()
                    reason = str(exc) if isinstance(exc, QuoteUnavailable) else "暂时无法读取或核验供应商行情"
                    if entry:
                        entry.checked = checked
                        entry.failure = reason
                    else:
                        entry = _Entry(None, 0, checked, reason)
                with self._lock:
                    self._cache[symbol] = entry
                    if len(self._cache) > 256:
                        self._cache.popitem(last=False)
            if not entry.quote or (entry.failure and monotonic() - entry.last_success > _FALLBACK_SECONDS):
                raise QuoteUnavailable(entry.failure)
            return _present(entry.quote, datetime.now(SHANGHAI), entry.failure)
