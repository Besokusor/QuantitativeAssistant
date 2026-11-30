from dataclasses import replace
from datetime import date, timedelta
import unittest

from quant_assistant.evaluation import evaluate
from quant_assistant.factor_signals import FACTOR_NAMES
from quant_assistant.factor_study import study_panel
from quant_assistant.holdout_data import Panel
from quant_assistant.signals import Bar, rank_candidates


def quotes(symbol, prices):
    day = date(2021, 1, 4)
    rows = []
    for price in prices:
        rows.append(Bar(day, symbol, price, price, price * 0.98, price, 100))
        day += timedelta(days=1)
        while day.weekday() >= 5:
            day += timedelta(days=1)
    return rows


class PriceFactorTests(unittest.TestCase):
    def test_low_breakout_needs_first_close_above_prior_traded_highs(self):
        rows = quotes("A", [25, 9] + [11] * 249 + [12, 13])
        day = rows[-2].date
        item, = rank_candidates(rows, day, strategy="low_breakout")
        self.assertEqual(item.breakout_level, 11)
        self.assertAlmostEqual(item.breakout_margin, 12 / 11 - 1)
        self.assertAlmostEqual(item.score, 100 * (1 - (12 - 9) / (25 - 9)))
        self.assertEqual(rank_candidates(rows, rows[-1].date, strategy="low_breakout"), [])
        for idx, changes in ((-3, {"high": 12}), (-2, {"high": 13, "low": 10.5, "close": 11}),
                             (-23, {"volume": 0})):
            altered = rows.copy()
            altered[idx] = replace(altered[idx], **changes)
            self.assertEqual(rank_candidates(altered, day, strategy="low_breakout"), [])
        strong = quotes("B", [13, 9] + [11] * 249 + [12, 13])
        self.assertEqual(rank_candidates(strong, day, strategy="low_breakout"), [])
        self.assertEqual(len(rank_candidates(strong, day, strategy="low_breakout", low_gate="none")), 1)

    def test_high52_uses_intraday_high_and_clips_past_and_future(self):
        rows = quotes("A", [10] * 255)
        rows[0] = replace(rows[0], high=100)
        rows[3] = replace(rows[3], high=20)
        rows[-1] = replace(rows[-1], high=300)
        day = rows[253].date
        at_signal, = rank_candidates(rows, day, strategy="high52")
        self.assertEqual(at_signal.high_52w_ratio, 0.5)
        self.assertEqual(at_signal.drawdown, 0.0)
        self.assertIsNone(at_signal.range_position)
        rows[3] = replace(rows[3], volume=0)
        self.assertEqual(rank_candidates(rows, day, strategy="high52")[0].score, 100)

    def test_momentum_lags_both_endpoints_and_ranks_negative_values(self):
        prices = [100.0] * 253
        prices[-22] = 80.0
        prices[-21:] = [500.0] * 21
        rows = quotes("A", prices)
        other = quotes("B", [100.0] * 231 + [90.0] + [40.0] * 21)
        result = rank_candidates(rows + other, rows[-1].date, strategy="momentum_12_1")
        self.assertEqual([r.symbol for r in result], ["B", "A"])
        self.assertAlmostEqual(result[0].momentum_12_1, -.1)
        self.assertAlmostEqual(result[1].score, -20)
        for idx in (0, -22, -7):
            invalid = rows.copy()
            invalid[idx] = replace(invalid[idx], volume=0)
            self.assertEqual(rank_candidates(invalid, invalid[-1].date, strategy="momentum_12_1"), [])

    def test_study_anchor_and_all_phases_match_public_evaluation(self):
        dates = quotes("A", [100 + i * .1 for i in range(340)])
        rows = []
        for j in range(12):
            rows.extend(quotes(str(j), [10 + j + i * (.015 + .001 * j) + (i % 9) * .013
                                        for i in range(len(dates))]))
        panel = Panel("test", "test", dates[0].date, dates[0].date, dates[273].date, dates[-1].date)
        report = study_panel(rows, panel, {r.symbol for r in rows}, set())
        for summary in report["strategies"]:
            key = summary["strategy"]
            self.assertIn(key, FACTOR_NAMES)
            if key == "low_breakout":
                self.assertEqual(summary["phase_count"], 0)
                self.assertEqual(summary["paired_recovery"]["mean_net_return"]["periods"], 0)
            else:
                self.assertEqual(summary["phase_count"], 20)
            for phase in summary["phases"]:
                expected = evaluate(rows, strategy=key, anchor_lookback=274 + phase["offset"])
                self.assertEqual(phase["periods"], expected.periods)
                if expected.mean_excess_return is None:
                    self.assertIsNone(phase["mean_excess_return"])
                else:
                    self.assertAlmostEqual(phase["mean_excess_return"], expected.mean_excess_return)
            self.assertEqual(summary["selected"], summary["measured"])
            self.assertEqual(summary["paired_periods"], summary["active_periods"])
