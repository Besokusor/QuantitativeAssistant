import unittest
from dataclasses import replace
from datetime import date, timedelta
from unittest.mock import patch

from quant_assistant.evaluation import evaluate
from quant_assistant.signals import Bar, rank_candidates


def quotes(symbol, prices):
    """Build a weekday calendar with open, close input and ordinary two-sided bars."""
    day = date(2023, 1, 2)
    rows = []
    for opening, close in prices:
        while day.weekday() > 4:
            day += timedelta(days=1)
        rows.append(Bar(day, symbol, opening, max(opening, close) + 1,
                        min(opening, close) - 1, close, 1000))
        day += timedelta(days=1)
    return rows


class EvaluationTests(unittest.TestCase):
    def setUp(self):
        closes = [100 - 40 * i / 230 for i in range(231)] + [60 + 0.2 * i for i in range(21)]
        self.signal = quotes("A", [(p, p) for p in closes] + [(80, 75), (76, 88)])
        self.pool = quotes("B", [(100, 100)] * 253 + [(100, 98)])

    def test_entry_exit_round_trip_and_matched_benchmark(self):
        # Young listing is tradable on both endpoints but lacks signal-date history.
        young = [replace(row, symbol="IPO") for row in self.pool[-5:]]
        result = evaluate(list(reversed(self.signal + self.pool + young)), horizon=2, cost_bps=10)
        fee_ratio = (1 - 0.001) / (1 + 0.001)
        candidate = (88 / 80) * fee_ratio - 1
        benchmark = (candidate + (98 / 100) * fee_ratio - 1) / 2
        self.assertEqual((result.periods, result.active_periods, result.selected, result.measured),
                         (1, 1, 1, 1))
        self.assertEqual((result.benchmark_periods, result.win_rate), (1, 1))
        self.assertAlmostEqual(result.mean_net_return, candidate)
        self.assertAlmostEqual(result.mean_benchmark_return, benchmark)
        self.assertAlmostEqual(result.mean_excess_return, candidate - benchmark)

    def test_only_past_window_reaches_screen_and_periods_do_not_overlap(self):
        bars = self.signal + quotes("B", [(100, 100)] * 258)
        calendar = sorted({bar.date for bar in bars})
        seen = []

        def capture(history, *, as_of, limit, strategy):
            bars_seen = list(history)
            seen.append((as_of, sorted({bar.date for bar in bars_seen})))
            return rank_candidates(bars_seen, as_of, limit, strategy=strategy)

        with patch("quant_assistant.evaluation.rank_candidates", side_effect=capture):
            result = evaluate(bars, horizon=2)
        self.assertEqual(result.periods, 3)
        self.assertEqual(seen, [(calendar[i], calendar[i - 251:i + 1]) for i in (251, 253, 255)])

    def test_strategies_use_the_same_anchor_and_select_different_histories(self):
        # A is rebounding from a year-long decline; B has gained across both
        # lagged momentum windows despite being well below an intervening peak.
        recovering = [100.0] * 22 + [bar.close for bar in self.signal[:-2]]
        trending = [50 + 0.05 * i for i in range(274)]
        trending[80] = 100
        a = quotes("A", [(p, p) for p in recovering] + [(80, 75), (76, 88)])
        b = quotes("B", [(p, p) for p in trending] + [(100, 100), (100, 98)])
        observations = {}
        for strategy in ("recovery", "trend", "defensive"):
            result = evaluate(a + b, horizon=2, cost_bps=0, strategy=strategy, anchor_lookback=274)
            self.assertEqual((result.periods, result.benchmark_periods), (1, 1))
            self.assertAlmostEqual(result.mean_benchmark_return, 0.04)
            observations[strategy] = result
        self.assertEqual(observations["recovery"].selected, 2)
        self.assertEqual(observations["defensive"].selected, 2)
        self.assertEqual(observations["trend"].selected, 1)
        self.assertAlmostEqual(observations["trend"].mean_net_return, -0.02)

    def test_unobservable_or_blocked_endpoints_are_counted_as_unmeasured(self):
        bars = self.signal
        locked_up = replace(bars[-2], open=80, high=80, low=80, close=80)
        locked_down = replace(bars[-1], open=70, high=70, low=70, close=70)
        for modified in (
            bars[:-2] + [bars[-1]], bars[:-1], bars[:-2] + [locked_up, bars[-1]],
            bars[:-1] + [locked_down], bars[:-1] + [replace(bars[-1], volume=0)],
        ):
            with self.subTest(endpoint=modified[-1]):
                result = evaluate(self.pool + modified, horizon=2)
                self.assertEqual((result.periods, result.selected, result.measured), (1, 1, 0))
                self.assertEqual(result.benchmark_periods, 0)
                self.assertIsNone(result.mean_net_return)
                self.assertIsNone(result.win_rate)
                self.assertIsNone(result.mean_excess_return)

    def test_empty_windows_and_invalid_arguments(self):
        self.assertEqual(evaluate(self.signal[:-1], horizon=2).periods, 0)
        self.assertEqual(evaluate(self.pool, horizon=2).active_periods, 0)
        with self.assertRaisesRegex(ValueError, r"T\+1"):
            evaluate(self.signal, horizon=1)
        for options in ({"horizon": 0}, {"limit": 0}, {"cost_bps": -0.1},
                        {"strategy": "missing"}, {"strategy": "trend", "anchor_lookback": 252},
                        {"cost_bps": float("nan")}, {"cost_bps": 10000}):
            with self.assertRaises(ValueError):
                evaluate([], **options)
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            evaluate([self.signal[0], self.signal[0]])
