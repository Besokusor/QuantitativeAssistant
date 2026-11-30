"""Read-only local dashboard for exported candidate and validation results."""

import csv
import json
import math
import re
import sqlite3
from datetime import date
from functools import lru_cache, partial
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .snapshots import CHART_HISTORY, chart_window, managed_exports, read_chart, read_screens
from .portable import PACKAGE, SNAPSHOT, bundled_snapshot, has_local_dashboard, snapshot_chart


_ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
}
_PRICE_FILENAME = re.compile(r"^hs300-([0-9]{8})\.csv$")
_CANDIDATE_TEXT = {"industry", "industry_status", "industry_date", "report_period", "published", "available_date",
                   "financial_status", "source", "filing_url"}


def _csv_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        yield from csv.DictReader(stream)


def _number(text):
    try:
        value = float(text)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _candidate_value(key, value):
    if key in _CANDIDATE_TEXT:
        return value or None
    if key in {"industry_pass", "financial_pass"}:
        if isinstance(value, bool):
            return value
        return {"true": True, "false": False, "1": True, "0": False}.get((value or "").strip().lower())
    return _number(value)


def _report(directory, name, keys, warnings):
    path = directory / name
    if not path.is_file():
        return None
    try:
        with path.open(encoding="utf-8-sig") as stream:
            report = json.load(stream)
        if not isinstance(report, dict):
            raise ValueError("report must be an object")
        result = report if keys is None else {key: report[key] for key in keys if key in report}
        if name == "diagnosis.json":
            result["strategies"] = {
                strategy: {"summary": metrics.get("summary", {})}
                for strategy, metrics in report.get("strategies", {}).items()
                if isinstance(metrics, dict)
            }
        return result
    except (OSError, ValueError, TypeError, AttributeError):
        warnings.append(f"{name} 无法读取，请检查文件格式。")
        return None


def dashboard_data(directory: Path, *, include_reference_reports: bool = False) -> dict:
    """Merge dated snapshots, replacing repeated date/strategy groups as a unit."""
    warnings = []
    names = {}
    if (directory / "stock-names.csv").is_file():
        for row in _csv_rows(directory / "stock-names.csv"):
            names[row.get("symbol") or row.get("code")] = row.get("name") or row.get("code_name")

    snapshots = {}
    versions = {}
    runs = {}
    dates = set()
    try:
        exported = managed_exports(directory)
    except (OSError, sqlite3.Error):
        exported = set()

    def normalize(row):
        day = date.fromisoformat(row["date"]).isoformat()
        symbol, strategy = row["symbol"].strip(), row["strategy"].strip()
        rank = int(row["rank"])
        if not symbol or not strategy or rank < 1:
            raise ValueError("invalid candidate")
        cand = {k: _candidate_value(k, v) for k, v in row.items()
                if k not in {"date", "symbol", "strategy", "name", "rank"}}
        cand.update(date=day, symbol=symbol, strategy=strategy, rank=rank,
                    name=row.get("name") or names.get(symbol) or "")
        return cand

    def group(day, strategy, version, universe, picks):
        if universe is not None or version >= versions.get((day, strategy), -1):
            versions[day, strategy] = version
            snapshots[day, strategy] = picks
            dates.add(day)
            runs.setdefault(day, {})[strategy] = {"count": len(picks), "universe_size": universe}

    for path in sorted(directory.glob("candidates*.csv"), key=lambda p: (p.stat().st_mtime_ns, p.name)):
        groups = {}
        try:
            for row in _csv_rows(path):
                cand = normalize(row)
                groups.setdefault((cand["date"], cand["strategy"]), []).append(cand)
            for (day, strategy), picks in groups.items():
                group(day, strategy, path.stat().st_mtime_ns, None, picks)
            dated = re.fullmatch(r"candidates-(\d{4})(\d{2})(\d{2})\.csv", path.name)
            if not groups and dated and path.name not in exported:
                dates.add(date.fromisoformat("-".join(dated.groups())).isoformat())
        except (OSError, ValueError, TypeError, AttributeError, KeyError, csv.Error):
            warnings.append(f"{path.name} 无法读取，请核对候选日期、策略与排名列。")
    try:
        for day, strategy, version, universe, rows in read_screens(directory):
            group(day, strategy, version, universe, [normalize(r) for r in rows])
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
        warnings.append("筛选运行历史读取异常，请核对 screen-history.sqlite3。")
    diagnosis = _report(directory, "diagnosis.json",
                        ("title", "findings", "period_start", "period_end", "note"), warnings)
    validation = _report(directory, "validation.json",
                         ("title", "target_definition", "note", "verdict", "success_criterion_met", "panels"), warnings)
    relapses = _report(directory, "relapses.json", None, warnings)
    confirmation = _report(directory, "confirmation-validation.json", None, warnings)
    # A fresh watchlist can use the published study; its candidates always come from the selected directory.
    if include_reference_reports and SNAPSHOT.exists():
        if not (directory / "validation.json").exists():
            validation = bundled_snapshot()["dashboard"].get("validation")
        if not (directory / "confirmation-validation.json").exists():
            confirmation = bundled_snapshot()["dashboard"].get("confirmation")
    factor_file = "factor-validation.json"
    factor_source = directory if (directory / factor_file).is_file() else PACKAGE / "sample"
    factor_validation = _report(factor_source, factor_file, None, warnings)
    gate_path = directory / "gate-phases.csv"
    if not gate_path.is_file():
        gate_path = PACKAGE / "research" / "gate-phases.csv"
    gate_study = []
    if gate_path.is_file():
        try:
            gate_study = [{**{k: row[k] for k in ("panel", "strategy", "gate")},
                           **{k: _number(row[k]) for k in
                              ("offset", "periods", "active", "excess", "paired_net_delta", "paired_hit_delta")}}
                          for row in _csv_rows(gate_path)]
        except (OSError, KeyError, csv.Error):
            warnings.append("低位门槛实验结果无法读取。")
    return {"candidates": [r for group in snapshots.values() for r in group],
            "dates": sorted(dates, reverse=True), "runs": runs, "diagnosis": diagnosis,
            "validation": validation, "relapses": relapses, "confirmation": confirmation,
            "factor_validation": factor_validation, "gate_study": gate_study, "warnings": warnings}


@lru_cache(maxsize=2)
def _chart_history(path: Path, modified_ns: int, size: int, day: str):
    sessions = {}
    for row in _csv_rows(path):
        if row["date"] <= day:
            session = sessions.setdefault(row["date"], {})
            price, volume = _number(row["close"]), _number(row["volume"])
            if price and price > 0 and volume and volume > 0:
                session[row["symbol"]] = price
    return {d: sessions[d] for d in sorted(sessions)[-CHART_HISTORY:]}


def chart_data(directory: Path, symbol: str, day: str, strategy: str | None = None) -> dict:
    """Select the nearest compatible price snapshot and only past trading closes."""
    target = date.fromisoformat(day).isoformat()
    if not re.fullmatch(r"[\w.\-]{1,32}", symbol):
        raise ValueError("股票代码无效")
    snapshots = sorted(p for p in directory.glob("hs300-*.csv")
                       if _PRICE_FILENAME.fullmatch(p.name) and p.stem[6:] >= target.replace("-", ""))
    points = read_chart(directory, target, strategy, symbol)
    if points is None:
        points = []
        for path in snapshots:
            stat = path.stat()
            sessions = _chart_history(path, stat.st_mtime_ns, stat.st_size, target)
            history = chart_window(sessions, {d: session.get(symbol) for d, session in sessions.items()})
            if any(close is not None for _, close, _ in history):
                points = history
                break
    series = [(d, close) for d, close, _ in points if close is not None]
    return {"symbol": symbol, "date": target, "series": series, "points": points}


class _DashboardHandler(BaseHTTPRequestHandler):
    def __init__(self, *args, directory, sample_if_empty=False, **kwargs):
        self.directory = directory
        self.sample_if_empty = sample_if_empty
        super().__init__(*args, **kwargs)

    def _reply(self, status, content_type, body):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; script-src 'self'; style-src 'self'; "
                         "connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_GET(self):
        url = urlsplit(self.path)
        try:
            if url.path in _ASSETS:
                filename, content_type = _ASSETS[url.path]
                self._reply(200, content_type, (Path(__file__).parent / "web" / filename).read_bytes())
                return
            use_sample = self.sample_if_empty and not has_local_dashboard(self.directory)
            if url.path == "/api/dashboard":
                result = (bundled_snapshot()["dashboard"] if use_sample
                          else dashboard_data(self.directory, include_reference_reports=True))
            elif url.path == "/api/chart":
                params = parse_qs(url.query)
                symbol, day, strategy = (params.get(k, [""])[0] for k in ("symbol", "date", "strategy"))
                result = (snapshot_chart(bundled_snapshot(), symbol, day, strategy) if use_sample
                          else chart_data(self.directory, symbol, day, strategy))
            else:
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            self._reply(200, "application/json; charset=utf-8",
                        json.dumps(result, ensure_ascii=False, allow_nan=False).encode())
        except (BrokenPipeError, ConnectionResetError):
            return
        except ValueError as exc:
            self._reply(400, "text/plain; charset=utf-8", str(exc).encode())
        except (OSError, KeyError, csv.Error):
            self._reply(500, "text/plain; charset=utf-8", "本地数据文件读取失败".encode())

    do_HEAD = do_GET


def serve(data_dir: Path | None, host: str = "127.0.0.1", port: int = 8765) -> None:
    handler = partial(_DashboardHandler, directory=Path(data_dir or "data").resolve(),
                      sample_if_empty=data_dir is None)
    with ThreadingHTTPServer((host, port), handler) as server:
        print(f"研究页面 http://{host}:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
