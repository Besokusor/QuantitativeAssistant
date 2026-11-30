from functools import partial
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
import unittest

from quant_assistant.dashboard import _DashboardHandler
from quant_assistant.dashboard_updates import MarketUpdates


class DashboardUpdateTests(unittest.TestCase):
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
