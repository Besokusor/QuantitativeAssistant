import unittest
from dataclasses import replace
from datetime import date, timedelta

from quant_assistant.data import demo_bars
from quant_assistant.diagnosis import diagnose, market_sessions, path_marks
from quant_assistant.signals import Bar


class DiagnosisTests(unittest.TestCase):
    def test_disaggregated_periods_reconstruct_reported_excess(self):
        report = diagnose(demo_bars())
        for rule in report["strategies"].values():
            for p in rule["periods"]:
                if p["excess"] is not None:
                    parts = p["low_minus_benchmark"] + p["gate_minus_low"] + p["ranking_increment"]
                    self.assertAlmostEqual(parts, p["excess"])
                    self.assertLessEqual(p["measured"], p["selected"])

    def test_path_outcome_requires_each_mark_and_new_progress_after_day_five(self):
        start = date(2020, 1, 1)
        bars = [Bar(start + timedelta(days=i), "a", 10, 11, 9, 10.5, 100) for i in range(21)]
        days, sessions, traded = market_sessions(bars)
        self.assertEqual(len(days), len(traded["a"]))
        fee = 0.001
        net5, net10, hit = path_marks("a", sessions, 0, fee, 0.1)
        self.assertGreater(net5, 0)
        self.assertEqual(net5, net10)
        self.assertTrue(hit)
        self.assertFalse(path_marks("a", sessions, 0, fee, net5)[2])
        sessions[10]["a"] = replace(sessions[10]["a"], volume=0)
        self.assertEqual(path_marks("a", sessions, 0, fee, 0.1), (net5, None, None))
