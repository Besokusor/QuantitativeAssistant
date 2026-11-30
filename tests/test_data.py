import codecs
import unittest
from dataclasses import replace
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from quant_assistant.data import demo_bars, read_bars, write_bars, write_csv
from quant_assistant.signals import Bar, rank_candidates


class DataTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "行情.csv"
        self.bar = Bar(date(2024, 2, 20), "DEMO.A", 9.5, 11, 9, 10, 1000)

    def test_nested_roundtrip_bom_and_halt(self):
        path = self.path.parent / "子目录" / self.path.name
        stopped = replace(self.bar, symbol="DEMO.B", volume=0)
        write_bars(path, [stopped, self.bar])
        self.assertTrue(path.read_bytes().startswith(codecs.BOM_UTF8))
        self.assertEqual(read_bars(path), [self.bar, stopped])

    def test_read_reports_duplicate_and_invalid_rows(self):
        header = "date,symbol,open,high,low,close,volume\n"
        first = "2024-02-20,A,10,11,9,10,1000\n"
        for bad in (
            first,
            "2024-02-21,B,10,11,9,12,1",
            "2024-02-21,B,10,11,9,NaN,1",
            "2024-02-21,B,10,11,-1,10,1",
            "2024-02-21,B,10,11,9,10,-1",
            "2024-02-21,B,10,11,9,10,inf",
            "2024-02-21,B,10,11,9,10",
            "2024-02-21,B,10,11,9,10,1000,1",
            "2024-02-30,B,10,11,9,10,1000",
            '2024-02-21,"bad',
        ):
            with self.subTest(row=bad):
                self.path.write_text(header + first + bad, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "第 3 行"):
                    read_bars(self.path)

    def test_failed_write_preserves_previous_file_and_cleans_up(self):
        write_bars(self.path, [self.bar])
        previous = self.path.read_bytes()
        bad = replace(self.bar, symbol="DEMO.B", volume=-5)
        with self.assertRaisesRegex(ValueError, "第 3 行"):
            write_bars(self.path, [self.bar, bad])
        self.assertEqual(self.path.read_bytes(), previous)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_header_empty_and_missing_fields(self):
        for header in ("", "date,symbol", "date,symbol,open,high,low,close,volume",
                       "date,symbol,open,high,low,close,volume,volume"):
            with self.subTest(header=header):
                self.path.write_text(header, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "第 1 行"):
                    read_bars(self.path)

    def test_empty_rankings_can_be_exported(self):
        write_csv(self.path, ["symbol", "score"], [])
        self.assertEqual(self.path.read_text(encoding="utf-8-sig").strip(), "symbol,score")

    def test_demo_covers_repeated_signals_and_counterexamples(self):
        bars = demo_bars()
        dates = sorted({bar.date for bar in bars})
        self.assertEqual(len(dates), 500)
        self.assertTrue(all(day.weekday() < 5 for day in dates))
        self.assertTrue(rank_candidates(bars, dates[-1]))
        self.assertEqual([item.symbol for item in rank_candidates(bars, dates[-1], strategy="trend")],
                         ["DEMO.TREND"])
        historical = [rank_candidates(bars, day) for day in dates[251::10]]
        self.assertGreater(sum(bool(items) for items in historical), 2)
        selected = {item.symbol for items in historical for item in items}
        self.assertEqual(selected, {"DEMO.RECOVER", "DEMO.CYCLE", "DEMO.TREND"})
