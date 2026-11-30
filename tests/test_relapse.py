from datetime import date, timedelta
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from quant_assistant.relapse import factor_attribution, outcome, relapse_events, summarize
from quant_assistant.signals import Bar


class RelapseTests(unittest.TestCase):
    def test_factor_groups_keep_unknown_out_of_denominator(self):
        def event(industry, financial, status, measured):
            return {"status": status, "sustained_measured": measured,
                    "factors": {"industry_pass": industry, "financial_pass": financial}}

        stats = factor_attribution([event(True, True, "relapse", False),
                                    event(True, True, "sustained", True),
                                    event(False, False, "other", True),
                                    event(None, False, "relapse", True),
                                    event(False, None, "other", False)])
        self.assertEqual((stats["comparable"], stats["day5_winners"]), (3, 5))
        both, _, _, neither = stats["cells"]
        self.assertEqual((both["relapse_rate"], both["sustained_rate"]), (.5, 1))
        self.assertEqual(neither["n"], 1)
        self.assertIsNone(stats["cells"][1]["relapse_rate"])
        self.assertEqual(stats["groups"]["relapse"]["comparable"], 1)
        self.assertEqual(stats["groups"]["relapse"]["total"], 2)
        finance_yes, finance_no = stats["financial_cells"]
        self.assertEqual((finance_yes["n"], finance_no["n"]), (2, 2))
        self.assertEqual(finance_no["relapses"], 1)

    def test_fee_boundary_and_missing_marks(self):
        self.assertEqual(outcome(.02, 0, False), "relapse")
        self.assertEqual(outcome(.02, -.01, None), "relapse")
        self.assertEqual(outcome(None, -.01, None), "unmeasured")
        self.assertEqual(outcome(.02, None, None), "unmeasured")
        self.assertEqual(outcome(0, -.01, False), "other")
        self.assertEqual(outcome(.02, .01, False), "other")
        self.assertEqual(outcome(.02, .03, True), "sustained")

    def test_missing_intermediate_mark_and_blocked_entry(self):
        days = [date(2020, 1, 1) + timedelta(days=i) for i in range(294)]
        signal = 273
        bars = []
        for i, d in enumerate(days):
            step = i - signal
            for code in ("relapse", "sustained", "blocked"):
                close = {5: 104, 6: 100.1, 10: 105, 20: 110}.get(step, 100)
                if code == "relapse" and step == 20:
                    close = 99
                volume = 0 if code == "relapse" and step == 10 else 1000
                bar = Bar(d, code, 100, max(close, 101), min(close, 99), close, volume)
                if code == "blocked" and step == 1:
                    bar = Bar(d, code, 110, 110, 110, 110, 1000)
                bars.append(bar)

        def picks(history, today, limit, *, strategy):
            self.assertEqual(max(b.date for b in history), days[signal])
            self.assertEqual((today, limit, strategy), (days[signal], 10, "improved"))
            return [SimpleNamespace(symbol=c, range_position=.25, momentum=.02, volatility=.15)
                    for c in ("relapse", "sustained", "blocked")]

        def load_factors(codes, signals, targets):
            self.assertEqual(codes, {"relapse", "sustained", "blocked"})
            self.assertEqual(signals, [days[signal]])
            self.assertEqual(targets, {(days[signal], code) for code in codes})

            def get(history, day, codes):
                self.assertEqual(len(history), 21)
                self.assertEqual(history[-1]["relapse"].date, day)
                return {code: {"industry_pass": False, "financial_pass": True} for code in codes}

            return get

        with patch("quant_assistant.relapse.rank_candidates", side_effect=picks):
            events = relapse_events(bars, "known", days[signal], {}, load_factors)
        failure, sustained, blocked = events
        self.assertEqual(failure["status"], "relapse")
        self.assertIsNone(failure["net10"])
        self.assertEqual(failure["first_nonpositive_after5"], str(days[signal + 6]))
        self.assertAlmostEqual(failure["net5"], 1.04 * .999 / 1.001 - 1)
        self.assertEqual(sustained["status"], "sustained")
        self.assertEqual(blocked["status"], "unmeasured")
        summary = summarize(events)
        self.assertEqual((summary["selected"], summary["measured"], summary["sustained_measured"]), (3, 2, 1))
        self.assertEqual((summary["day5_winners"], summary["relapses"], summary["sustained"]), (2, 1, 1))
        self.assertEqual(summary["failed_day10_measured"], 0)
        self.assertEqual(summary["relapse_rate"], .5)
        self.assertEqual(summary["attribution"]["comparable"], 2)
        self.assertIsNone(summarize([])["relapse_rate"])
