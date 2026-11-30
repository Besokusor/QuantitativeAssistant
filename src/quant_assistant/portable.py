"""Build and read a browser-only snapshot from the same data the local API serves."""

import json
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile

from .snapshots import DATABASE, snapshot_pool


PACKAGE = Path(__file__).resolve().parent
SNAPSHOT = PACKAGE / "sample" / "dashboard.html"
PAYLOAD_TAG = '<script type="application/json" id="offline-data">'


def has_local_dashboard(directory: Path) -> bool:
    return (any(directory.glob("candidates*.csv"))
            or (directory / DATABASE).is_file()
            or any((directory / name).is_file() for name in
                   ("diagnosis.json", "validation.json", "relapses.json", "confirmation-validation.json",
                    "factor-validation.json", "gate-phases.csv")))


@lru_cache(maxsize=1)
def bundled_snapshot():
    page = SNAPSHOT.read_text(encoding="utf-8")
    _, marker, tail = page.partition(PAYLOAD_TAG)
    if not marker:
        raise ValueError("随项目附带的快照缺少数据。")
    return json.loads(tail.split("</script>", 1)[0])


def snapshot_chart(snapshot, symbol: str, day: str, strategy: str):
    key = f"{day}|{symbol}"
    charts = snapshot["charts"]
    return charts.get(f"{key}|{strategy}", charts.get(key, {"symbol": symbol, "date": day, "series": []}))


def export_dashboard(directory: Path, output: Path) -> None:
    from .dashboard import chart_data, dashboard_data

    if not has_local_dashboard(directory):
        raise ValueError(f"找不到可导出的候选或研究报告：{directory}")
    pool = snapshot_pool(directory)
    dashboard = dashboard_data(directory, include_reference_reports=True, pool=pool)
    if pool:
        dashboard["pool"] = pool
    dashboard["snapshot_label"] = "历史快照 · 离线查看"
    charts = {}
    for candidate in dashboard["candidates"]:
        day, code, strategy = (candidate[k] for k in ("date", "symbol", "strategy"))
        chart = chart_data(directory, code, day, strategy)
        key = f"{day}|{code}"
        if key not in charts:
            charts[key] = chart
        elif chart != charts[key]:
            charts[f"{key}|{strategy}"] = chart
    # Escape markup-significant characters so even imported company names stay text.
    payload = json.dumps({"dashboard": dashboard, "charts": charts}, ensure_ascii=False,
                         separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")
    web = PACKAGE / "web"
    page = (web / "index.html").read_text(encoding="utf-8")
    css = (web / "app.css").read_text(encoding="utf-8")
    js = (web / "app.js").read_text(encoding="utf-8")
    page = page.replace('<link rel="stylesheet" href="/app.css">', f"<style>{css}</style>")
    page = page.replace('  <script src="/app.js" defer></script>\n', "")
    page = page.replace("</body>", f"{PAYLOAD_TAG}{payload}</script>\n<script>{js}</script>\n</body>")
    output.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=output.parent, delete=False) as handle:
        tmp = Path(handle.name)
    try:
        tmp.write_text(page, encoding="utf-8")
        tmp.replace(output)
    finally:
        tmp.unlink(missing_ok=True)
