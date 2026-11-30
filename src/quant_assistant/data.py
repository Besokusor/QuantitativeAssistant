"""CSV input/output and deterministic, synthetic daily prices."""

from __future__ import annotations

import csv
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import asdict
from datetime import date, timedelta
from math import cos, isfinite, pi, sin
from pathlib import Path
from tempfile import NamedTemporaryFile

from .signals import Bar


FIELDS = ("date", "symbol", "open", "high", "low", "close", "volume")


def _validate(bar: Bar, seen: set[tuple[date, str]]) -> None:
    if type(bar.date) is not date or not isinstance(bar.symbol, str) or not bar.symbol.strip():
        raise ValueError("日期或股票代码无效")
    if bar.symbol != bar.symbol.strip() or "\n" in bar.symbol or "\r" in bar.symbol:
        raise ValueError("股票代码包含额外空白")
    prices = (bar.open, bar.high, bar.low, bar.close)
    if not all(isfinite(value) and value > 0 for value in prices):
        raise ValueError("开高低收必须是大于零的有限数值")
    if not (bar.low <= bar.open <= bar.high and bar.low <= bar.close <= bar.high):
        raise ValueError("开盘价和收盘价必须位于最低价与最高价之间")
    if not isfinite(bar.volume) or bar.volume < 0:
        raise ValueError("成交量必须是非负有限数值")
    key = (bar.date, bar.symbol)
    if key in seen:
        raise ValueError(f"{bar.symbol} 在 {bar.date} 有重复日线")
    seen.add(key)


def read_bars(path: Path) -> list[Bar]:
    """Read UTF-8 daily bars, accepting an optional BOM and named columns in any order."""
    bars = []
    seen: set[tuple[date, str]] = set()
    with Path(path).open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle, strict=True)
        try:
            names = reader.fieldnames or []
            missing = [field for field in FIELDS if field not in names]
            if missing or len(set(names)) != len(names):
                raise ValueError(f"第 1 行表头缺列或列名重复，必需列为 {','.join(FIELDS)}")
            for row in reader:
                try:
                    if None in row or any(value is None for value in row.values()):
                        raise ValueError("列数与表头不一致")
                    day_text = row["date"].strip()
                    day = date.fromisoformat(day_text)
                    if day.isoformat() != day_text:
                        raise ValueError("日期须使用 YYYY-MM-DD")
                    bar = Bar(day, row["symbol"].strip(), *(float(row[field]) for field in FIELDS[2:]))
                    _validate(bar, seen)
                except ValueError as exc:
                    raise ValueError(f"第 {reader.line_num} 行：{exc}") from exc
                bars.append(bar)
        except csv.Error as exc:
            raise ValueError(f"第 {reader.reader.line_num} 行 CSV 格式错误：{exc}") from exc
    if not bars:
        raise ValueError("第 1 行表头后没有日线数据")
    return sorted(bars, key=lambda bar: (bar.date, bar.symbol))


def write_csv(path: Path, fieldnames: Sequence[str], rows: Iterable[dict]) -> None:
    """Atomically replace a UTF-8 BOM CSV, including a header for an empty result."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8-sig",
                                newline="", delete=False) as handle:
            temporary = Path(handle.name)
            writer = csv.DictWriter(handle, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def write_bars(path: Path, bars: Sequence[Bar]) -> None:
    """Write validated bars in input order. A failed write preserves an existing file."""
    if not bars:
        raise ValueError("没有可写入的日线数据")

    def rows() -> Iterator[dict]:
        seen: set[tuple[date, str]] = set()
        for line, bar in enumerate(bars, start=2):
            try:
                _validate(bar, seen)
            except (ValueError, TypeError) as exc:
                raise ValueError(f"第 {line} 行：{exc}") from exc
            yield asdict(bar)

    write_csv(path, FIELDS, rows())


def demo_bars() -> list[Bar]:
    """Five synthetic symbols over 500 weekdays. No market data or exchange calendar."""
    symbols = ("DEMO.RECOVER", "DEMO.CYCLE", "DEMO.FALL", "DEMO.RISE", "DEMO.TREND")
    bars = []
    previous: dict[str, float] = {}
    day = date(2024, 1, 2)
    for i in range(500):
        while day.weekday() >= 5:
            day += timedelta(days=1)
        prices = (
            80 * (1 + 0.25 * cos(2 * pi * (i + 113) / 168)),
            50 * (1 + 0.30 * cos(2 * pi * (i + 50) / 203)) + 0.20 * sin(i / 3),
            120 * 0.9986**i,
            35 * 1.0013**i,
            # A temporary peak interrupts a gradual advance, then prices recover near the low.
            40 + 0.08 * i + max(0, 55 * (1 - abs(i - 402) / 47)),
        )
        for offset, (symbol, price) in enumerate(zip(symbols, prices)):
            close = round(price, 4)
            opening = round(previous.get(symbol, close) * (1 + 0.001 * sin(i + offset)), 4)
            high = round(max(opening, close) * 1.005, 4)
            low = round(min(opening, close) * 0.995, 4)
            volume = 1_000_000 + 150_000 * offset + round(50_000 * sin(i / 6 + offset))
            bars.append(Bar(day, symbol, opening, high, low, close, volume))
            previous[symbol] = close
        day += timedelta(days=1)
    return sorted(bars, key=lambda bar: (bar.date, bar.symbol))
