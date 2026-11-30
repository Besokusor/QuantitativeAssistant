import unittest
from datetime import date, timedelta
from types import SimpleNamespace

from quant_assistant.gate_study import _period, _phase_summary, study_panel
from quant_assistant.holdout_data import Panel
from quant_assistant.signals import Bar, rank_candidates


def weekdays(n):
    result = []
    day = date(2022, 1, 3)
    while len(result) < n:
        if day.weekday() < 5:
            result.append(day)
        day += timedelta(days=1)
    return result


class GateStudyTests(unittest.TestCase):
    def test_relax_only_the_two_price_gates_and_keep_the_same_score(self):
        days = weekdays(252)
        bars = []
        # The first two sessions fix the year's low at 60 and high at 100.
        for code, final in (("original", 76), ("relaxed", 84), ("outside", 94), ("falling", 65)):
            path = [60, 100] + [75] * 229 + [70 + (final - 70) * j / 20 for j in range(21)]
            bars.extend(Bar(day, code, close, close, close, close, 100) for day, close in zip(days, path))
        for strategy in ("recovery", "improved"):
            def select(**kwargs):
                return {c.symbol: c for c in rank_candidates(bars, days[-1], strategy=strategy, **kwargs)}
            original, relaxed, none = (select(low_gate=gate) for gate in ("original", "relaxed", "none"))
            self.assertEqual(original, select())
            self.assertEqual(set(original), {"original"})
            self.assertEqual(set(relaxed), {"original", "relaxed"})
            self.assertEqual(set(none), {"original", "relaxed", "outside"})
            for code in relaxed:
                self.assertEqual(none[code], relaxed[code])
        with self.assertRaisesRegex(ValueError, "低位门槛"):
            rank_candidates(bars, days[-1], low_gate="unknown")

    def test_both_high_distance_and_position_bounds_are_inclusive(self):
        days = weekdays(252)
        def passes(floor, last, gate):
            levels = [floor, 100] + [96] * 229 + [last - 5 + j / 4 for j in range(21)]
            bars = [Bar(d, "A", v, v, v, v, 1) for d, v in zip(days, levels)]
            return bool(rank_candidates(bars, days[-1], low_gate=gate))
        # Keep the relevant position limit loose to isolate the high-distance limit.
        self.assertTrue(passes(85, 90, "original"))
        self.assertFalse(passes(85, 90.01, "original"))
        self.assertTrue(passes(90, 95, "relaxed"))
        self.assertFalse(passes(90, 95.01, "relaxed"))
        self.assertTrue(passes(60, 78, "original"))
        self.assertFalse(passes(60, 78.01, "original"))
        self.assertTrue(passes(60, 86, "relaxed"))
        self.assertFalse(passes(60, 86.01, "relaxed"))

    def test_increments_use_only_matched_dates_and_separate_label_coverage(self):
        a, b = [SimpleNamespace(symbol=s) for s in ("a", "b")]
        first = _period([a], {"a": .12, "b": -.02}, {"b": True})
        second = _period([b], {"a": .12, "b": -.02}, {"b": True})
        empty = _period([], {}, {})
        out = _phase_summary([first, second], [second, empty])
        self.assertEqual((out["net_periods"], out["hit_periods"]), (2, 1))
        self.assertEqual((out["paired_net_periods"], out["paired_hit_periods"]), (1, 0))
        self.assertAlmostEqual(out["paired_net_delta"], .14)
        self.assertIsNone(out["paired_hit_delta"])
        self.assertAlmostEqual(out["mean_net"], .05)
        self.assertAlmostEqual(out["excess"], 0)
        self.assertEqual(out["hit_rate"], 1)
        self.assertEqual(out["hit_excess"], 0)

    def test_all_offsets_keep_no_signal_dates_and_stop_at_the_final_exit(self):
        days = weekdays(327)
        bars = [Bar(d, "A", 100, 101, 99, 100, 5) for d in days]
        panel = Panel("test", "test", days[0], days[0], days[274], days[-1])
        rows = study_panel(panel, bars, {"A"}, set())
        self.assertEqual(len(rows), 2 * 3 * 20)
        for r in rows:
            i = 274 + r["offset"]
            indices = range(i, len(days) - 20, 20)
            self.assertEqual(r["periods"], len(indices))
            self.assertEqual(r["first_signal"], str(days[i]))
            self.assertEqual(r["last_exit"], str(days[indices[-1] + 20]))
            self.assertEqual(r["active"], 0)
            self.assertIsNone(r["paired_net_delta"])
        with self.assertRaisesRegex(ValueError, "成员"):
            study_panel(panel, bars, {"A", "MISSING"}, set())
