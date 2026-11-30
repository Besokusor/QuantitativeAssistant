import unittest
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from quant_assistant.holdout_data import Panel
from quant_assistant.signals import Bar
from quant_assistant.validation import evaluate_panel, paired_interval


def synthetic_panel():
    days = []
    day = date(2020, 1, 2)
    while len(days) < 345:
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    signals = (277, 297, 317)
    panel = Panel("test", "合成数据", days[270], days[0], days[signals[0]], days[337])
    bars = []
    for i, day in enumerate(days):
        for symbol in ("A", "B", "C"):
            close = 100.0
            volume = 10000.0
            for signal in signals:
                offset = i - signal
                if offset in (5, 10, 20):
                    close = {5: 105.0, 10: 108.0, 20: 111.0}[offset]
                if symbol == "B" and offset == 20:
                    close = 104.0  # Still a net profit, below day five.
                if symbol == "C" and offset == 10:
                    volume = 0.0
            bars.append(Bar(day, symbol, 100, max(close, 100) + 1, 98, close, volume))
    return days, signals, panel, bars


class ValidationTests(unittest.TestCase):
    def test_signal_window_excludes_future_and_pairing_uses_same_dates(self):
        days, indices, panel, bars = synthetic_panel()
        chosen = {
            "improved": (("A",), ("B",), ()),
            "recovery": (("A", "B"), (), ("B",)),
        }
        signals = [days[i] for i in indices]

        def pick(history, signal_date, limit, *, strategy):
            self.assertEqual(limit, 10)
            closes = sorted({b.date for b in history})
            i = days.index(signal_date)
            self.assertEqual(closes, days[i - 273:i + 1])
            codes = chosen.get(strategy, ((), (), ()))[signals.index(signal_date)]
            return [SimpleNamespace(symbol=code) for code in codes]

        # Out-of-panel quotes, even from unrelated symbols, cannot affect the replay.
        bars.extend(Bar(d, "EXTRA", 1, 1, 1, 1, 1) for d in (days[0] - timedelta(days=1), days[-1]))
        with patch("quant_assistant.validation.rank_candidates", side_effect=pick):
            report = evaluate_panel(bars, panel, {"A", "B", "C"}, set())
        rows = {s["strategy"]: s for s in report["strategies"]}
        self.assertEqual([p["date"] for p in report["observations"]], [str(d) for d in signals])
        self.assertEqual(report["period_end"], str(days[337]))
        self.assertEqual(rows["recovery"]["continued_rate"], 0.25)
        self.assertEqual(rows["improved"]["continued_rate"], 0.5)
        self.assertEqual(rows["improved"]["paired_periods"], 1)
        self.assertEqual(rows["improved"]["paired_delta"], 0.5)
        self.assertIsNone(rows["improved"]["ci_low"])
        self.assertEqual(rows["trend"]["active_periods"], 0)
        self.assertIsNone(rows["trend"]["continued_rate"])

    def test_halted_intermediate_mark_excludes_only_path_label(self):
        _, _, panel, bars = synthetic_panel()
        with patch("quant_assistant.validation.rank_candidates", return_value=[SimpleNamespace(symbol="C")]):
            report = evaluate_panel(bars, panel, {"A", "B", "C", "NO_QUOTES"}, {"NO_QUOTES"})
        first_period = report["observations"][0]
        first = first_period["strategies"]["improved"]
        self.assertEqual(first_period["benchmark_n"], 3)
        self.assertEqual(first_period["benchmark_hit"], 0.5)
        self.assertEqual(report["missing_symbols"], ["NO_QUOTES"])
        self.assertEqual((first["selected"], first["net_measured"], first["measured"]), (1, 1, 0))
        self.assertGreater(first["mean_net"], 0)
        self.assertIsNone(first["continued_rate"])
        with self.assertRaises(ValueError):
            evaluate_panel(bars, panel, {"A", "B", "C"}, {"A"})

    def test_block_interval_treats_missing_as_unobserved(self):
        self.assertEqual(paired_interval([None, 0.25, None]), (None, None))
        self.assertEqual(paired_interval([0.25, None, 0.25, None, 0.25, None]), (0.25, 0.25))
