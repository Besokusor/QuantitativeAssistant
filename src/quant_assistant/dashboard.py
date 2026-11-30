"""Local dashboard for candidate snapshots, validation and user-triggered updates."""

import csv
import json
import math
import re
import sqlite3
from datetime import date
from functools import lru_cache, partial
from hashlib import sha256
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from urllib.request import urlopen
import webbrowser

from .snapshots import (CHART_HISTORY, POOL_NAMES, chart_window, managed_exports, published_roster,
                        read_chart, read_screens, snapshot_pool)
from .portable import PACKAGE, SNAPSHOT, bundled_snapshot, has_local_dashboard, snapshot_chart
from .dashboard_updates import MarketUpdates
from .intraday import QuoteService, QuoteUnavailable


_ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
}
_PRICE_FILENAME = re.compile(r"^hs300-([0-9]{8})\.csv$")
_API_VERSION = 5
_CANDIDATE_TEXT = {"industry", "industry_status", "industry_date", "report_period", "published", "available_date",
                   "financial_status", "source", "filing_url"}


def _csv_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        yield from csv.DictReader(stream)


@lru_cache(maxsize=32)
def _market_coverage(path: Path, modified_ns: int):
    counts = {"sh": 0, "sz": 0, "bj": 0, "traded": 0}
    for row in _csv_rows(path):
        counts[row["exchange"]] += 1
        counts["traded"] += int(row["traded_on_signal_day"])
    return counts


def _legacy_coverage(directory, dates, counts):
    for day in dates:
        if day not in counts:
            legacy = directory / ".market-cache" / f"universe-{day}.csv"
            if legacy.is_file():
                counts[day] = _market_coverage(legacy, legacy.stat().st_mtime_ns)
    return counts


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


def dashboard_data(directory: Path, *, include_reference_reports: bool = False, overview=False, pool=None) -> dict:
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
    coverage = {} if pool == "mainland_a" else None
    try:
        for day, strategy, version, universe, rows in read_screens(directory, coverage=coverage):
            group(day, strategy, version, universe, [normalize(r) for r in rows])
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
        warnings.append("筛选运行历史读取异常，请核对 screen-history.sqlite3。")
    reports = dashboard_reports(directory, include_reference_reports, overview=overview)
    if coverage is not None:
        reports["coverage"] = _legacy_coverage(directory, dates, coverage)
    warnings.extend(reports.pop("warnings"))
    return {"candidates": [r for group in snapshots.values() for r in group],
            "dates": sorted(dates, reverse=True), "runs": runs, **reports, "warnings": warnings}


_REPORTS = {"diagnosis": "diagnosis.json", "validation": "validation.json", "relapses": "relapses.json",
            "confirmation": "confirmation-validation.json", "factor_validation": "factor-validation.json"}
_EVIDENCE = ("validation", "confirmation", "factor_validation")


def _evidence_summary(name, report):
    if not report:
        return None
    if name == "confirmation":
        return {k: report[k] for k in ("periods", "protocol", "verdict", "comparisons") if k in report}
    panels = []
    for panel in report.get("panels", []):
        strategies = [{k: row[k] for k in ("strategy", "mean_excess_return", "ci_low", "ci_high") if k in row}
                      for row in panel.get("strategies", [])]
        panels.append({**{k: panel[k] for k in ("label", "universe_size") if k in panel}, "strategies": strategies})
    return {"panels": panels, "verdict": report.get("verdict")}


@lru_cache(maxsize=24)
def _file_summary(path, name, mtime_ns, size):
    warnings = []
    report = _report(path.parent, path.name, None, warnings)
    try:
        return _evidence_summary(name, report), warnings
    except (AttributeError, TypeError, KeyError):
        return None, [f"{path.name} 无法读取验证摘要，请核对样本与策略字段。"]


def dashboard_reports(directory, include_reference_reports, *, overview=False):
    warnings = []
    reports = {}
    for name in (_EVIDENCE if overview else _REPORTS):
        filename = _REPORTS[name]
        path = directory / filename
        if name == "factor_validation" and not path.is_file():
            path = PACKAGE / "sample" / filename
        if path.is_file():
            if overview:
                stat = path.stat()
                reports[name], notes = _file_summary(path, name, stat.st_mtime_ns, stat.st_size)
                warnings.extend(notes)
            else:
                keys = {"diagnosis": ("title", "findings", "period_start", "period_end", "note"),
                        "validation": ("title", "target_definition", "note", "verdict",
                                       "success_criterion_met", "panels")}.get(name)
                reports[name] = _report(path.parent, filename, keys, warnings)
        else:
            report = bundled_snapshot()["dashboard"].get(name) if include_reference_reports and SNAPSHOT.exists() else None
            reports[name] = _evidence_summary(name, report) if overview else report
    if overview:
        return {**reports, "warnings": warnings}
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
    return {**reports, "gate_study": gate_study, "warnings": warnings}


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
    def __init__(self, *args, directory, sample_if_empty=False, updates=None, expanded_updates=None,
                 mainland_updates=None, quotes=None, fixed_pool=None, **kwargs):
        self.directory = directory
        self.sample_if_empty = sample_if_empty
        self.updates = updates
        self.expanded_updates = expanded_updates
        self.mainland_updates = mainland_updates
        self.quotes = quotes
        self.fixed_pool = fixed_pool
        super().__init__(*args, **kwargs)

    def _pool_context(self, params):
        values = params.get("pool", [self.fixed_pool or "hs300"])
        if len(values) != 1 or values[0] not in POOL_NAMES:
            raise ValueError("股票池无效")
        if self.fixed_pool:
            if values[0] != self.fixed_pool:
                raise ValueError(f"此目录属于{POOL_NAMES[self.fixed_pool]}")
            return self.fixed_pool, self.directory, self.updates
        if values[0] == "hs300":
            return values[0], self.directory, self.updates
        updates = self.mainland_updates if values[0] == "mainland_a" else self.expanded_updates
        return values[0], self.directory / "pools" / values[0], updates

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
                body = (Path(__file__).parent / "web" / filename).read_bytes()
                default = self.fixed_pool or ("mainland_a" if self.sample_if_empty and self.mainland_updates else None)
                if url.path == "/" and default:
                    body = body.replace(b"<body>", f'<body data-default-pool="{default}">'.encode("ascii"), 1)
                self._reply(200, content_type, body)
                return
            params = parse_qs(url.query, keep_blank_values=True)
            pool, directory, updates = self._pool_context(params)
            use_sample = pool == "hs300" and self.sample_if_empty and not has_local_dashboard(directory)
            if url.path == "/api/update" and updates is not None:
                result = {**updates.snapshot(), "workspace": _workspace_id(self.directory),
                          "api_version": _API_VERSION}
            elif url.path == "/api/dashboard":
                overview = params.get("view") == ["overview"]
                if use_sample:
                    result = bundled_snapshot()["dashboard"]
                    if overview:
                        result = {**{k: result[k] for k in ("candidates", "runs", "dates", "warnings", "snapshot_label")},
                                  **{k: _evidence_summary(k, result.get(k)) for k in _EVIDENCE}}
                else:
                    result = dashboard_data(directory, include_reference_reports=True, overview=overview, pool=pool)
                result = {**result, "pool": pool, "fixed_pool": self.fixed_pool}
            elif url.path == "/api/reports":
                if use_sample:
                    sample = bundled_snapshot()["dashboard"]
                    result = {k: sample.get(k) for k in (*_REPORTS, "gate_study", "warnings")}
                else:
                    result = dashboard_reports(directory, True)
            elif url.path == "/api/chart":
                symbol, day, strategy = (params.get(k, [""])[0] for k in ("symbol", "date", "strategy"))
                result = (snapshot_chart(bundled_snapshot(), symbol, day, strategy) if use_sample
                          else chart_data(directory, symbol, day, strategy))
            elif url.path == "/api/quote" and self.quotes is not None:
                result = self.quotes.get(params.get("symbol", [""])[0])
            elif url.path == "/api/universe.csv" and pool == "mainland_a":
                day = date.fromisoformat(params.get("date", [""])[0]).isoformat()
                csv_data = published_roster(directory, day)
                if csv_data is None:
                    legacy = directory / ".market-cache" / f"universe-{day}.csv"
                    if legacy.is_file() and day in dashboard_data(directory, overview=True)["dates"]:
                        csv_data = legacy.read_bytes()
                if csv_data is None:
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
                self._reply(200, "text/csv; charset=utf-8", csv_data)
                return
            else:
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            self._reply(200, "application/json; charset=utf-8",
                        json.dumps(result, ensure_ascii=False, allow_nan=False).encode())
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
        except ValueError as exc:
            self._reply(400, "text/plain; charset=utf-8", str(exc).encode())
        except QuoteUnavailable as exc:
            self._reply(503, "text/plain; charset=utf-8", str(exc).encode())
        except (OSError, KeyError, sqlite3.Error, csv.Error):
            self._reply(500, "text/plain; charset=utf-8", "本地数据文件读取失败".encode())

    do_HEAD = do_GET

    def do_POST(self):
        url = urlsplit(self.path)
        if url.path != "/api/update" or self.updates is None:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        port = self.server.server_port
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if port == 80:
            hosts.update(("localhost", "127.0.0.1"))
        host, origin = self.headers.get("Host", "").lower(), self.headers.get("Origin")
        if host not in hosts or (origin is not None and origin != f"http://{host}"):
            self.send_error(HTTPStatus.FORBIDDEN)
            return
        if self.headers.get_content_type() != "application/json":
            self.send_error(HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
            return
        try:
            _, _, updates = self._pool_context(parse_qs(url.query, keep_blank_values=True))
            if updates is None:
                raise ValueError()
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 64 or json.loads(self.rfile.read(length)) != {}:
                raise ValueError()
        except (ValueError, UnicodeError):
            self.send_error(HTTPStatus.BAD_REQUEST)
            return
        result = updates.start()
        self._reply(HTTPStatus.ACCEPTED, "application/json; charset=utf-8", json.dumps(result).encode())


def _workspace_id(directory):
    return sha256(str(directory).encode("utf-8")).hexdigest()[:16]

def _is_workspace_server(url, directory):
    try:
        with urlopen(url + "api/update", timeout=2) as r:
            info = json.load(r)
        return (info.get("application") == "quant-assistant" and info.get("api_version") == _API_VERSION
                and info.get("workspace") == _workspace_id(directory))
    except (OSError, ValueError, AttributeError):
        return False


def _workspace_handler(directory, *, sample_if_empty=False):
    pool = snapshot_pool(directory) or "hs300"
    pool_directory = directory.parent.name == "pools" and directory.name == pool
    fixed = pool if pool != "hs300" or pool_directory else None
    expanded = None if fixed else MarketUpdates(directory / "pools" / "all_a", pool="all_a")
    mainland = None if fixed else MarketUpdates(directory / "pools" / "mainland_a", pool="mainland_a")
    return partial(_DashboardHandler, directory=directory, updates=MarketUpdates(directory, pool=pool), fixed_pool=fixed,
                   expanded_updates=expanded, mainland_updates=mainland, quotes=QuoteService(), sample_if_empty=sample_if_empty)


def serve(data_dir: Path | None, host: str = "127.0.0.1", port: int = 8765, *, open_browser=False) -> None:
    directory = Path(data_dir or "data").resolve()
    handler = _workspace_handler(directory, sample_if_empty=data_dir is None)
    ports = range(port, min(port + 10, 65536)) if open_browser and port else [port]
    for candidate_port in ports:
        try:
            server = ThreadingHTTPServer((host, candidate_port), handler)
            break
        except OSError:
            if not open_browser:
                raise
            url = f"http://{host}:{candidate_port}/"
            if _is_workspace_server(url, directory):
                webbrowser.open(url)
                return
    else:
        server = ThreadingHTTPServer((host, 0), handler)
    with server:
        url = f"http://{host}:{server.server_port}/"
        print(f"研究页面 {url}", flush=True)
        if open_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
