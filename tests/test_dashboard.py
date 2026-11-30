import json
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from quant_assistant.dashboard import chart_data, dashboard_data
from quant_assistant.signals import Bar
from quant_assistant.snapshots import store_screen


class DashboardTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_merge_and_name_lookup(self):
        header = "date,strategy,rank,symbol,score,up_day_share\n"
        (self.root / "candidates-20261127.csv").write_text(
            header + "2026-11-27,recovery,1,sh.600001,66,\n", encoding="utf-8-sig")
        (self.root / "candidates-improved.csv").write_text(
            header + "2026-11-27,improved,1,sh.600001,55,0.6\n", encoding="utf-8-sig")
        (self.root / "stock-names.csv").write_text("symbol,name\nsh.600001,样例\n", encoding="utf-8-sig")
        result = dashboard_data(self.root)
        self.assertEqual(result["dates"], ["2026-11-27"])
        self.assertEqual({r["strategy"] for r in result["candidates"]}, {"recovery", "improved"})
        self.assertEqual({r["name"] for r in result["candidates"]}, {"样例"})
        self.assertIsNone(result["validation"])

    def test_zero_runs_replace_previous_groups_and_survive_reused_csv_path(self):
        day = date(2026, 11, 25)
        path = self.root / "candidates-20991231.csv"
        header = ["date", "strategy", "rank", "symbol"]
        path.write_text("date,strategy,rank,symbol\n2026-11-24,recovery,1,OLD\n", encoding="utf-8")
        rows = [dict(date=day, strategy="recovery", rank=1, symbol="A"),
                dict(date=day, strategy="trend", rank=1, symbol="B")]
        groups = ["recovery", "trend"]
        store_screen(path, header, rows, day=day, strategies=groups, bars=[])
        store_screen(path, header, [], day=day, strategies=["recovery"], bars=[])
        store_screen(path, header, [], day=day + timedelta(days=1), strategies=groups, bars=[])
        (self.root / "candidates-old-copy.csv").write_text(
            "date,strategy,rank,symbol\n2026-11-25,recovery,1,STALE\n", encoding="utf-8")
        result = dashboard_data(self.root)
        self.assertEqual(result["dates"], ["2026-11-26", "2026-11-25", "2026-11-24"])
        self.assertEqual({(r["date"], r["strategy"]) for r in result["candidates"]},
                         {("2026-11-24", "recovery"), ("2026-11-25", "trend")})
        self.assertEqual(result["runs"]["2026-11-26"]["trend"]["count"], 0)
        self.assertEqual(result["runs"]["2026-11-25"]["recovery"]["count"], 0)

    def test_archive_charts_keep_market_sessions_ma20_and_custom_universe(self):
        first = date(2025, 1, 1)
        days = [first + timedelta(days=i) for i in range(275)]
        bars = [Bar(d, "PEER", 30, 30, 30, 30, 1) for d in days]
        for i, d in enumerate(days):
            value = 100 + i
            if i != 35:
                bars.append(Bar(d, "WATCH", value, value, value, value, 1))
        row = {"date": days[-1], "strategy": "custom", "rank": 1, "symbol": "WATCH"}
        store_screen(self.root / "watchlist-picks.csv", list(row), [row], day=days[-1],
                     strategies=["custom"], bars=bars)
        result = chart_data(self.root, "WATCH", str(days[-1]), "custom")
        self.assertEqual(len(result["points"]), 252)
        self.assertEqual(result["points"][0], [str(days[23]), 123, 113.5])
        self.assertEqual(result["points"][12], [str(days[35]), None, None])
        self.assertEqual(result["points"][13][2], None)
        self.assertEqual(result["points"][-1], [str(days[-1]), 374, 364.5])
        self.assertEqual(len(result["series"]), 251)
        self.assertEqual(dashboard_data(self.root)["runs"][str(days[-1])]["custom"]["universe_size"], 2)

    def test_reports_preserve_negative_verdict_without_raw_events(self):
        (self.root / "validation.json").write_text(json.dumps(
            {"verdict": "未通过", "success_criterion_met": False, "panels": []}), encoding="utf-8")
        (self.root / "diagnosis.json").write_text(json.dumps(
            {"findings": [], "strategies": {"trend": {"summary": {"mean_excess": -0.01},
                                                      "events": ["many"]}}}), encoding="utf-8")
        data = dashboard_data(self.root)
        self.assertEqual(data["validation"]["verdict"], "未通过")
        self.assertFalse(data["validation"]["success_criterion_met"])
        self.assertEqual(data["diagnosis"]["strategies"]["trend"], {"summary": {"mean_excess": -0.01}})

    def test_chart_limits_to_traded_closes_as_of_signal(self):
        header = "symbol,date,close,volume\n"
        (self.root / "hs300-20261127.csv").write_text(header +
            "sh.600001,2026-11-27,8,300\nsh.600001,2026-11-26,7,0\nsh.600001,2026-11-25,9,100\n",
            encoding="utf-8-sig")
        (self.root / "hs300-cohort-20241231.csv").write_text(header +
            "sh.600001,2026-11-24,2000,99000\n", encoding="utf-8-sig")
        series = chart_data(self.root, "sh.600001", "2026-11-26")["series"]
        self.assertEqual(series, [("2026-11-25", 9.0)])

    def test_new_reports_preserve_an_empty_holdout_and_the_case_evidence(self):
        (self.root / "candidates-confirmed.csv").write_text(
            "date,strategy,rank,symbol,industry,report_period,published,available_date,industry_excess,industry_pass\n"
            "2026-08-28,confirmed,1,sh.600001,金融,2026-06-30,2026-08-09,2026-08-19,0.015,True\n", encoding="utf-8")
        (self.root / "relapses.json").write_text(json.dumps({"events": [{"status": "relapse",
            "factors": {"industry_pass": False, "financial_pass": None}}]}), encoding="utf-8")
        (self.root / "confirmation-validation.json").write_text(json.dumps({"strategies": [{"strategy":
            "confirmed", "selected": 0, "continued_rate": None}], "comparisons": []}), encoding="utf-8")
        result = dashboard_data(self.root)
        cand, = result["candidates"]
        self.assertEqual((cand["industry"], cand["report_period"], cand["available_date"], cand["industry_excess"]),
                         ("金融", "2026-06-30", "2026-08-19", .015))
        self.assertEqual(cand["published"], "2026-08-09")
        self.assertIs(cand["industry_pass"], True)
        self.assertFalse(result["relapses"]["events"][0]["factors"]["industry_pass"])
        self.assertIsNone(result["relapses"]["events"][0]["factors"]["financial_pass"])
        self.assertIsNone(result["confirmation"]["strategies"][0]["continued_rate"])
