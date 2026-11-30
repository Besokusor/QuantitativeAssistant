import csv
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from quant_assistant.cli import main
from quant_assistant.data import demo_bars, write_bars


class CliTests(unittest.TestCase):
    def test_replay_exports_only_candidates_known_on_requested_date(self):
        with TemporaryDirectory() as folder:
            source = Path(folder, "daily.csv")
            output = Path(folder, "result.csv")
            bars = demo_bars()
            write_bars(source, bars)
            with redirect_stdout(StringIO()):
                self.assertEqual(main(["screen", "--csv", str(source), "--out", str(output)]), 0)
            with output.open(encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.DictReader(handle))
            self.assertGreater(len(rows), 0)
            self.assertEqual(rows[0]["date"], str(bars[-1].date))
            with redirect_stdout(StringIO()):
                status = main(["screen", "--csv", str(source), "--out", str(output),
                               "--as-of", str(bars[0].date)])
            self.assertEqual(status, 0)
            with output.open(encoding="utf-8-sig", newline="") as handle:
                self.assertEqual(list(csv.DictReader(handle)), [])

    def test_rank_export_cannot_overwrite_price_input(self):
        with TemporaryDirectory() as folder:
            source = Path(folder, "daily.csv")
            write_bars(source, demo_bars()[:1])
            before = source.read_bytes()
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                self.assertEqual(main(["screen", "--csv", str(source), "--out", str(source)]), 1)
            self.assertEqual(source.read_bytes(), before)

    def test_multi_strategy_comparison_uses_matching_signal_dates(self):
        with TemporaryDirectory() as folder:
            output = Path(folder, "comparison.csv")
            with redirect_stdout(StringIO()):
                self.assertEqual(main(["evaluate", "--demo", "--out", str(output)]), 0)
            with output.open(encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual({r["strategy"] for r in rows},
                             {"recovery", "trend", "defensive", "improved", "high52", "momentum_12_1",
                              "low_breakout"})
            self.assertEqual({r["lookback_anchor"] for r in rows}, {"274"})
            self.assertEqual(len({r["periods"] for r in rows}), 1)
