from math import log
import unittest

from quant_assistant.improved import score_persistence


def prices(returns):
    result = [100.0]
    for multiplier in returns:
        result.append(result[-1] * multiplier)
    return result


class TestPersistence(unittest.TestCase):
    def test_scoring_uses_daily_path_and_one_trimmed_best_day(self):
        multipliers = [1.01, 0.996, 1.0, 1.02, 1.001] * 4
        result = score_persistence(prices(multipliers))
        self.assertIsNotNone(result)
        net = 4 * sum(log(gross) for gross in multipliers[:5]) - log(1.02)
        total = 4 * sum(abs(log(gross)) for gross in multipliers[:5]) - log(1.02)
        self.assertAlmostEqual(result.ex_best_return, (1.01 * 0.996 * 1.02 * 1.001) ** 4 / 1.02 - 1)
        self.assertAlmostEqual(result.up_day_share, 12 / 20)
        self.assertAlmostEqual(result.path_efficiency, net / total)
        self.assertAlmostEqual(result.score, 50 * (12 / 20 + net / total))
        self.assertAlmostEqual(result.first_10d, result.last_10d)

    def test_a_one_day_jump_cannot_rescue_otherwise_negative_path(self):
        self.assertIsNone(score_persistence(prices([1.001] * 10 + [0.993] * 9 + [1.11])))

    def test_each_ten_day_window_must_rise(self):
        for multipliers in ([0.999] * 10 + [1.02] * 10, [1.02] * 10 + [1.0] * 10):
            with self.subTest(multipliers=multipliers):
                self.assertIsNone(score_persistence(prices(multipliers)))

    def test_smooth_path_and_missing_or_invalid_inputs(self):
        self.assertAlmostEqual(score_persistence(prices([1.001] * 20)).score, 100.0)
        for closes in ([10.0] * 20, [10.0] * 20 + [float("nan")], [10.0] * 20 + [0]):
            with self.subTest(closes=closes):
                self.assertIsNone(score_persistence(closes))
