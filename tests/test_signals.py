import unittest
from dataclasses import replace
from datetime import date, timedelta
from math import sqrt
from statistics import stdev

from quant_assistant.signals import Bar, STRATEGY_LOOKBACK, rank_candidates


def business_dates(count):
    day = date(2023, 1, 2)
    result = []
    while len(result) < count:
        if day.weekday() < 5:
            result.append(day)
        day += timedelta(days=1)
    return result


def quotes(symbol, closes):
    return [
        Bar(day, symbol, close, close, close, close, 1000.0)
        for day, close in zip(business_dates(len(closes)), closes)
    ]


class SignalTests(unittest.TestCase):
    def setUp(self):
        self.closes = [100 - 40 * i / 230 for i in range(231)] + [60 + i * 0.2 for i in range(21)]
        self.rows = quotes("AAA", self.closes)
        self.last_date = self.rows[-1].date

    def test_features_and_score_match_hand_calculation(self):
        result, = rank_candidates(reversed(self.rows), self.last_date)
        expected_rebound = 64 / 63 - 1
        expected_momentum = 64 / 60 - 1
        last = self.closes[-21:]
        expected_vol = stdev([b / a - 1 for a, b in zip(last, last[1:])]) * sqrt(252)
        self.assertAlmostEqual(result.range_position, 0.10)
        self.assertAlmostEqual(result.drawdown, -0.36)
        self.assertAlmostEqual(result.rebound, expected_rebound)
        self.assertAlmostEqual(result.momentum, expected_momentum)
        self.assertAlmostEqual(result.volatility, expected_vol)
        self.assertAlmostEqual(result.score, 36 + 20 * expected_rebound / 0.08
                               + 25 * expected_momentum / 0.15 + 15 * (1 - expected_vol / 0.50))

    def test_future_quotes_do_not_leak(self):
        future = replace(self.rows[-1], date=self.last_date + timedelta(days=1), close=1000)
        self.assertEqual(rank_candidates(self.rows, self.last_date),
                         rank_candidates([future, *self.rows], self.last_date))
        self.assertEqual(rank_candidates(self.rows[:-1], self.last_date), [])

    def test_downtrend_flat_and_high_rebound_are_excluded(self):
        for closes in ([100 - i * 0.2 for i in range(252)],
                       [60] * 252, self.closes[:-1] + [97]):
            with self.subTest(last=closes[-1]):
                self.assertEqual(rank_candidates(quotes("AAA", closes), self.last_date), [])

    def test_missing_and_halted_bars(self):
        # BBB supplies the common calendar even when AAA stops reporting.
        calendar = quotes("BBB", [100] * 252)
        for index in (-1, -12):
            for halted in (False, True):
                bars = self.rows.copy()
                if halted:
                    bars[index] = replace(bars[index], volume=0)
                else:
                    bars.pop(index)
                with self.subTest(index=index, halted=halted):
                    self.assertEqual(rank_candidates(calendar + bars, self.last_date), [])
        self.assertEqual(len(rank_candidates(calendar + self.rows[12:], self.last_date)), 1)
        self.assertEqual(rank_candidates(calendar + self.rows[13:], self.last_date), [])

    def test_sparse_calendar_and_duplicate_detection(self):
        weekly = [replace(bar, date=self.last_date + timedelta(weeks=i)) for i, bar in enumerate(self.rows)]
        self.assertEqual(rank_candidates(weekly, weekly[-1].date), [])
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            rank_candidates(self.rows + self.rows[:1], self.last_date)

    def test_rank_limit_and_tie_breaker(self):
        tied = quotes("BBB", self.closes) + self.rows
        symbols = [item.symbol for item in rank_candidates(tied, self.last_date)]
        self.assertEqual(symbols, ["AAA", "BBB"])
        self.assertEqual(rank_candidates(tied, self.last_date, 1)[0].symbol, "AAA")
        with self.assertRaises(ValueError):
            rank_candidates(tied, self.last_date, 0)

    def test_trend_skip_month_skip_endpoints_and_volatility_floor(self):
        closes = [40, *([100] * 21), *self.closes]
        rows = quotes("TREND", closes)
        day = rows[-1].date
        item, = rank_candidates(rows, day, strategy="trend")
        six = closes[-22] / closes[-148] - 1
        twelve = closes[-22] / closes[-274] - 1
        self.assertAlmostEqual(item.trend_6m, six)
        self.assertAlmostEqual(item.trend_12m, twelve)
        self.assertLess(item.long_volatility, 0.05)
        q = (six + twelve) / (2 * 0.05)
        self.assertAlmostEqual(item.score, 100 * q / (1 + q))
        weaker = quotes("WEAKER", [45, *closes[1:]])
        self.assertEqual([c.symbol for c in rank_candidates(rows + weaker, day, strategy="trend")],
                         ["TREND", "WEAKER"])
        for index in (-274, -148, -22):
            with self.subTest(endpoint=index):
                halted = rows.copy()
                halted[index] = replace(halted[index], volume=0)
                self.assertEqual(rank_candidates(halted, day, strategy="trend"), [])
        self.assertEqual(rank_candidates(rows[1:], day, strategy="trend"), [])
        self.assertEqual(rank_candidates(rows + [replace(rows[-1], date=day + timedelta(days=1))],
                                         day, strategy="trend"), [item])

    def test_defensive_orders_by_adjacent_daily_volatility(self):
        smooth = quotes("SMOOTH", [100, *self.closes])
        prices = [bar.close * (1.02 if i < 220 and i % 2 else 1) for i, bar in enumerate(smooth)]
        # The halt between two prices removes both adjacent single-session returns.
        rough = quotes("ROUGH", prices)
        rough[80] = replace(rough[80], volume=0)
        results = rank_candidates(rough + smooth, smooth[-1].date, strategy="defensive")
        self.assertEqual([r.symbol for r in results], ["SMOOTH", "ROUGH"])
        adjacent = [b / a - 1 for i, (a, b) in enumerate(zip(prices, prices[1:])) if i not in (79, 80)]
        expected_vol = stdev(adjacent) * sqrt(252)
        self.assertAlmostEqual(results[1].long_volatility, expected_vol)
        self.assertAlmostEqual(results[1].score, 100 / (1 + expected_vol))
        self.assertIsNone(results[1].trend_6m)
        # Twelve scattered halts leave 228 usable daily returns, below the minimum of 230.
        for i in range(60, 84, 2):
            rough[i] = replace(rough[i], volume=0)
        self.assertEqual(rank_candidates(rough, rough[-1].date, strategy="defensive"), [])

    def test_independent_strategy_confirmation_and_validation(self):
        closes = [100, *self.closes]
        closes[-6:] = [65, 67, 67, 67, 67, 64.9]
        rows = quotes("STEADY", closes)
        day = rows[-1].date
        self.assertEqual(rank_candidates(rows, day), [])
        defensive, = rank_candidates(rows, day, strategy="defensive")
        self.assertLess(defensive.rebound, 0)
        self.assertGreater(defensive.momentum, 0)
        self.assertEqual(STRATEGY_LOOKBACK, {"recovery": 252, "trend": 274, "defensive": 253, "improved": 252,
                                             "high52": 252, "momentum_12_1": 253, "low_breakout": 252})
        with self.assertRaisesRegex(ValueError, "bogus"):
            rank_candidates([], day, strategy="bogus")
