from functools import partial
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
import unittest
from unittest.mock import Mock

from quant_assistant.dashboard import _DashboardHandler, _workspace_handler
from quant_assistant.dashboard_updates import MarketUpdates
from quant_assistant.intraday import QuoteUnavailable
from quant_assistant.snapshots import DATABASE


class DashboardUpdateTests(unittest.TestCase):
    def test_opening_a_copied_legacy_mainland_directory_binds_its_worker_and_overview(self):
        with TemporaryDirectory() as folder:
            directory = Path(folder)
            with closing(sqlite3.connect(directory / DATABASE)) as db, db:
                db.execute("CREATE TABLE market_updates (day TEXT, universe INTEGER)")
                db.execute("INSERT INTO market_updates VALUES ('2026-11-27',5580)")
                db.execute("CREATE TABLE screens (day TEXT,strategy TEXT,version INTEGER,universe INTEGER,records TEXT)")
                db.execute("INSERT INTO screens VALUES ('2026-11-27','trend',1,5580,'[]')")
            handler = _workspace_handler(directory)
            self.assertEqual(handler.keywords["updates"].pool, "mainland_a")
            with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
                thread = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
                thread.start()
                def get(path):
                    with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=3)) as conn:
                        conn.request("GET", path)
                        res = conn.getresponse()
                        return res.status, res.read()
                try:
                    self.assertIn(b'data-default-pool="mainland_a"', get("/")[1])
                    home = json.loads(get("/api/dashboard?view=overview")[1])
                    self.assertEqual((home["pool"], home["dates"]), ("mainland_a", ["2026-11-27"]))
                    self.assertNotIn("relapses", home)
                    self.assertNotIn("observations", home["confirmation"])
                    self.assertTrue(home["validation"]["panels"][0]["universe_size"])
                    self.assertTrue(json.loads(get("/api/reports")[1])["relapses"]["events"])
                    self.assertEqual(json.loads(get("/api/update")[1])["pool"], "mainland_a")
                    self.assertEqual(get("/api/dashboard?pool=hs300")[0], 400)
                finally:
                    server.shutdown()
                    thread.join()

    def test_pool_routes_keep_candidates_charts_and_jobs_separate(self):
        with TemporaryDirectory() as folder:
            directory = Path(folder)
            regular = MarketUpdates(directory)
            expanded = Mock()
            expanded.start.return_value = {"status": "running", "pool": "all_a"}
            mainland = Mock()
            mainland.start.return_value = {"status": "running", "pool": "mainland_a"}
            day = "2026-11-27"
            pool = directory / "pools" / "mainland_a"
            roster = pool / ".market-cache" / f"universe-{day}.csv"
            roster.parent.mkdir(parents=True)
            roster.write_text("symbol,name,exchange,source,rows,traded_on_signal_day\n"
                              "bj.920001,示例,bj,新浪财经,274,1\n", encoding="utf-8")
            (pool / "candidates-20261127.csv").write_text("date,symbol,strategy,rank\n", encoding="utf-8")
            quotes = Mock()
            quotes.get.return_value = {"symbol": "bj.920001", "as_of": "2026-11-30T10:01:02+08:00"}
            handler = partial(_DashboardHandler, directory=directory, sample_if_empty=True,
                              updates=regular, expanded_updates=expanded, mainland_updates=mainland, quotes=quotes)
            with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
                thread = Thread(target=server.serve_forever, args=(0.05,), daemon=True)
                thread.start()
                def call(path, method="GET"):
                    http = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
                    try:
                        http.request(method, path, "{}" if method == "POST" else None,
                                     {"Content-Type": "application/json"})
                        response = http.getresponse()
                        return response.status, response.read()
                    finally:
                        http.close()
                try:
                    sample = json.loads(call("/api/dashboard")[1])
                    self.assertEqual(sample["pool"], "hs300")
                    candidate = sample["candidates"][0]
                    wide = json.loads(call("/api/dashboard?pool=all_a")[1])
                    self.assertEqual((wide["pool"], wide["dates"], wide["candidates"]), ("all_a", [], []))
                    national = json.loads(call("/api/dashboard?pool=mainland_a")[1])
                    self.assertEqual(national["coverage"][day], {"sh": 0, "sz": 0, "bj": 1, "traded": 1})
                    self.assertIn(b'data-default-pool="mainland_a"', call("/")[1])
                    url = "/api/universe.csv?date=" + day
                    self.assertEqual(call(url + "&pool=mainland_a"), (200, roster.read_bytes()))
                    self.assertEqual(call(url + "&pool=all_a")[0], 404)
                    self.assertEqual(call("/api/universe.csv?date=2026-11-26&pool=mainland_a")[0], 404)
                    self.assertEqual(call("/api/universe.csv?date=bad&pool=mainland_a")[0], 400)
                    chart = "/api/chart?symbol={symbol}&date={date}&strategy={strategy}".format(**candidate)
                    self.assertTrue(json.loads(call(chart)[1])["points"])
                    self.assertFalse(json.loads(call(chart + "&pool=all_a")[1])["points"])
                    self.assertEqual(call("/api/update?pool=all_a", "POST")[0], 202)
                    expanded.start.assert_called_once()
                    self.assertEqual(call("/api/update?pool=mainland_a", "POST")[0], 202)
                    mainland.start.assert_called_once()
                    self.assertEqual(regular.snapshot()["status"], "idle")
                    self.assertEqual(call("/api/dashboard?pool=bad")[0], 400)
                    self.assertEqual(call("/api/update?pool=bad", "POST")[0], 400)
                    self.assertEqual(json.loads(call("/api/quote?symbol=bj.920001")[1]), quotes.get.return_value)
                    quotes.get.side_effect = QuoteUnavailable("行情不可用")
                    self.assertEqual(call("/api/quote?symbol=bj.920001")[0], 503)
                finally:
                    server.shutdown()
                    thread.join()

    def test_one_post_starts_a_job_and_gets_only_report_its_state(self):
        started, finish = Event(), Event()
        calls = []
        def run(directory, progress):
            calls.append(directory)
            progress("已校验 10/300 只")
            started.set()
            finish.wait(4)
            return {"date": "2026-11-27", "counts": {"recovery": 0}, "universe_size": 300}

        with TemporaryDirectory() as folder:
            directory = Path(folder)
            updates = MarketUpdates(directory, run)
            handler = partial(_DashboardHandler, directory=directory, updates=updates)
            with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
                thread = Thread(target=server.serve_forever, args=(0.05,), daemon=True)
                thread.start()
                port = server.server_port
                def call(method, body=None, **headers):
                    http = HTTPConnection("127.0.0.1", port, timeout=3)
                    try:
                        http.request(method, "/api/update", body, headers)
                        result = http.getresponse()
                        return result.status, result.read()
                    finally:
                        http.close()
                try:
                    self.assertEqual(json.loads(call("GET")[1])["status"], "idle")
                    self.assertEqual(call("POST", "{}", **{"Content-Type": "text/plain"})[0], 415)
                    self.assertEqual(call("POST", "{}", **{"Content-Type": "application/json",
                                                           "Origin": "https://example.org"})[0], 403)
                    self.assertEqual(calls, [])
                    headers = {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}"}
                    job = json.loads(call("POST", "{}", **headers)[1])
                    self.assertTrue(started.wait(3))
                    same = json.loads(call("POST", "{}", **headers)[1])
                    self.assertEqual(same["job_id"], job["job_id"])
                    self.assertEqual(same["message"], "已校验 10/300 只")
                    finish.set()
                    deadline = monotonic() + 3
                    while updates.snapshot()["status"] == "running" and monotonic() < deadline:
                        sleep(0.01)
                    state = json.loads(call("GET")[1])
                    self.assertEqual((state["status"], state["trade_date"]), ("success", "2026-11-27"))
                    self.assertEqual(calls, [directory])
                finally:
                    finish.set()
                    server.shutdown()
                    thread.join()

    def test_failure_can_be_retried_without_leaving_running_status(self):
        def fail(directory, progress):
            raise ValueError("当日日线尚未发布")
        job = MarketUpdates(Path("."), fail)
        first = job.start()
        deadline = monotonic() + 3
        while job.snapshot()["status"] == "running" and monotonic() < deadline:
            sleep(0.01)
        self.assertEqual(job.snapshot()["status"], "error")
        self.assertIn("日线", job.snapshot()["message"])
        self.assertNotEqual(first["job_id"], job.start()["job_id"])
