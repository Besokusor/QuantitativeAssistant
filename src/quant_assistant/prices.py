"""Download daily, backward-adjusted Shanghai and Shenzhen equity prices."""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager, redirect_stdout
from datetime import date
from math import isfinite
import re
import sys

from .signals import Bar


DAILY_FIELDS = "date,code,open,high,low,close,volume,adjustflag,tradestatus"
_A_SHARE = re.compile(r"(?:sh\.6[0-9]{5}|sz\.(?:00|30)[0-9]{4})")
# BaoStock 0.9.x codes for an expired login or socket/connection failure.
_TRANSIENT_CODES = {"10001001", *(f"1000200{i}" for i in range(1, 9))}
_PRICE_ATTEMPTS = 3


class PriceDataError(RuntimeError):
    """A complete, valid response could not be obtained from the provider."""


class _SessionError(PriceDataError):
    """A new connection can safely repeat the current read."""


class MissingPriceHistory(PriceDataError):
    """Provider has no usable adjusted rows for this symbol and interval."""


class UnadjustedHistory(MissingPriceHistory):
    """Every returned bar is explicitly unadjusted, including latest when current."""

    def __init__(self, symbol, start, end, latest):
        super().__init__(f"{symbol} 在 {start} 至 {end} 仅返回未复权日线")
        self.latest = latest


class _QuoteSocket:
    """Convert EOF to the network error expected by BaoStock 0.9.4's read loop."""

    def __init__(self, connection):
        self.connection = connection

    def __getattr__(self, name):
        return getattr(self.connection, name)

    def recv(self, size):
        chunk = self.connection.recv(size)
        if not chunk:
            raise ConnectionError("BaoStock 已关闭行情连接")
        return chunk


def _check_result(result, label: str) -> None:
    if result is None:
        raise PriceDataError(f"BaoStock {label}没有返回结果")
    if result.error_code != "0":
        error = _SessionError if result.error_code in _TRANSIENT_CODES else PriceDataError
        raise error(f"BaoStock {label}失败（{result.error_code}）：{result.error_msg}")


def _login(bs, label: str) -> None:
    _check_result(bs.login(), label)
    # BaoStock stores its new socket in this module after each successful login.
    context = sys.modules.get("baostock.common.context")
    connection = getattr(context, "default_socket", None)
    if connection is not None and not isinstance(connection, _QuoteSocket):
        connection.settimeout(30.0)
        context.default_socket = _QuoteSocket(connection)


@contextmanager
def _session():
    try:
        import baostock as bs
    except ImportError as exc:
        raise PriceDataError("无法导入 BaoStock 数据依赖，请运行 uv sync --extra market") from exc

    # The SDK prints connection messages. Keep stdout available for CLI output.
    with redirect_stdout(sys.stderr):
        try:
            _login(bs, "登录")
            try:
                yield bs
            finally:
                bs.logout()
        except OSError as exc:
            raise PriceDataError(f"BaoStock 连接中断：{exc}") from exc


def _rows(result, required: Sequence[str], label: str) -> Iterator[dict[str, str]]:
    _check_result(result, label)
    fields = result.fields
    if len(fields) != len(set(fields)) or not set(required).issubset(fields):
        raise PriceDataError(f"BaoStock {label}返回的字段不完整：{fields}")
    while result.next():
        _check_result(result, label)
        values = result.get_row_data()
        if len(values) != len(fields):
            raise PriceDataError(f"BaoStock {label}返回的数据列数有误")
        yield dict(zip(fields, values))
    # next() can fail while fetching a later page, after valid rows were read.
    _check_result(result, label)
    # In SDK 0.9.4 an empty network reply on a page boundary leaves error_code
    # at zero and the old full page in result.data. Normal exhaustion leaves a
    # partial or empty final page (also when the total is an exact multiple).
    page = getattr(result, "data", None)
    if page and len(page) == int(result.per_page_count):
        raise _SessionError(f"BaoStock {label} 的下一页未返回")


def _parse_bar(row: dict[str, str], symbol: str, start: date, end: date) -> Bar:
    try:
        day = date.fromisoformat(row["date"])
        opening, high, low, close = (float(row[key]) for key in ("open", "high", "low", "close"))
        volume = float(row["volume"]) if row["tradestatus"] == "1" else 0.0
    except (TypeError, ValueError) as exc:
        raise PriceDataError(f"{symbol} 日线日期、价格或成交量无效（{row['date']}）") from exc
    if row["code"] != symbol or not start <= day <= end:
        raise PriceDataError(f"{symbol} 返回了请求范围外的日线（{row['code']} {day}）")
    if row["adjustflag"] not in ("1", "3") or row["tradestatus"] not in ("0", "1"):
        raise PriceDataError(f"{symbol} {day} 的复权标记或交易状态有误")
    if not all(isfinite(value) for value in (opening, high, low, close, volume)):
        raise PriceDataError(f"{symbol} {day} 的行情包含非有限数值")
    if not (0 < low <= opening <= high and low <= close <= high and volume >= 0):
        raise PriceDataError(f"{symbol} {day} 的价格区间或成交量无效")
    return Bar(date=day, symbol=symbol, open=opening, high=high, low=low, close=close, volume=volume)


def _read_symbol(bs, symbol: str, start: date, end: date) -> list[Bar]:
    result = bs.query_history_k_data_plus(
        symbol, DAILY_FIELDS, start_date=start.isoformat(), end_date=end.isoformat(),
        frequency="d", adjustflag="1",
    )
    by_date = {}
    unadjusted: list[date] = []
    for row in _rows(result, DAILY_FIELDS.split(","), symbol):
        bar = _parse_bar(row, symbol, start, end)
        if unadjusted and bar.date <= unadjusted[-1]:
            raise PriceDataError(f"{symbol} {bar.date} 与未复权前缀的日期重叠或顺序有误")
        if row["adjustflag"] == "3":
            if by_date:
                raise PriceDataError(f"{symbol} {bar.date} 在后复权区间内返回未复权日线")
            unadjusted.append(bar.date)
            continue
        if bar.date in by_date:
            raise PriceDataError(f"{symbol} {bar.date} 有重复日线")
        by_date[bar.date] = bar
    if not by_date:
        if unadjusted:
            raise UnadjustedHistory(symbol, start, end, unadjusted[-1])
        raise MissingPriceHistory(f"{symbol} 在 {start} 至 {end} 没有日线，请检查代码和日期")
    if unadjusted:
        print(f"{symbol} 已剔除 {unadjusted[0]} 至 {unadjusted[-1]} 的 {len(unadjusted)} 行未复权日线",
              file=sys.stderr, flush=True)
    return list(by_date.values())


def _read_prices(bs, symbols: Sequence[str], start: date, end: date) -> list[Bar]:
    bars = []
    for number, symbol in enumerate(symbols, start=1):
        for attempt in range(1, _PRICE_ATTEMPTS + 1):
            try:
                if attempt > 1:
                    _login(bs, "重新登录")
                bars.extend(_read_symbol(bs, symbol, start, end))
                break
            except (_SessionError, OSError) as exc:
                if attempt == _PRICE_ATTEMPTS:
                    raise PriceDataError(f"{symbol} 恢复连接后仍然读取失败：{exc}") from exc
                print(f"{symbol} 连接中断，将重新登录并重读此股票日线（{attempt}/{_PRICE_ATTEMPTS - 1}）",
                      file=sys.stderr, flush=True)
        if len(symbols) >= 50 and (number % 50 == 0 or number == len(symbols)):
            print(f"已获取 {number}/{len(symbols)} 只股票的日线", file=sys.stderr, flush=True)
    return sorted(bars, key=lambda bar: (bar.date, bar.symbol))


def _check_period(start: date, end: date) -> None:
    if start > end:
        raise ValueError("开始日期应早于或等于截止日期")


def fetch_prices(symbols: Sequence[str], start: date, end: date) -> list[Bar]:
    """Fetch every requested symbol in the inclusive interval, or raise."""
    _check_period(start, end)
    codes = list(dict.fromkeys(symbol.strip().lower() for symbol in symbols))
    if not codes:
        raise ValueError("请提供至少一个沪深 A 股代码")
    for symbol in codes:
        if not _A_SHARE.fullmatch(symbol):
            raise ValueError(f"无效的沪深 A 股代码 {symbol!r}，示例 sh.600000、sz.000001")
    with _session() as bs:
        return _read_prices(bs, codes, start, end)


def fetch_hs300(start: date, end: date, *, pool_date: date | None = None) -> list[Bar]:
    """Use the CSI 300 members at pool_date (default end) for the full price interval."""
    _check_period(start, end)
    if pool_date is None:
        pool_date = end
    if pool_date > end:
        raise ValueError("成分股日期应早于或等于行情截止日期")
    with _session() as bs:
        result = bs.query_hs300_stocks(date=pool_date.isoformat())
        members = set()
        snapshot_dates = set()
        for row in _rows(result, ("updateDate", "code"), "沪深300成分股"):
            try:
                snapshot = date.fromisoformat(row["updateDate"])
            except ValueError as exc:
                raise PriceDataError("沪深300成分股的快照日期无效") from exc
            if snapshot > pool_date or not _A_SHARE.fullmatch(row["code"]):
                raise PriceDataError(f"沪深300成分股快照有误（{snapshot} {row['code']}）")
            snapshot_dates.add(snapshot)
            members.add(row["code"])
        if not members:
            raise PriceDataError(f"{pool_date} 查不到沪深300成分股")
        if len(snapshot_dates) != 1:
            raise PriceDataError(f"{pool_date} 返回了多个日期的沪深300成分股快照")
        print(f"沪深 300 成分快照 {next(iter(snapshot_dates))}，共 {len(members)} 只股票",
              file=sys.stderr, flush=True)
        return _read_prices(bs, sorted(members), start, end)
