import errno
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

from quant_assistant.data import read_bars, write_bars
from quant_assistant.prices import PriceDataError
from quant_assistant.signals import Bar, STRATEGIES
from quant_assistant.snapshots import managed_exports, read_chart, read_screens, store_screen
from quant_assistant.update_market import (SHANGHAI, _calendar, _check_quotes, _members,
                                           _screen, _stock_history, _update_lock, run_market_update)


class MarketUpdateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.code = "sh.600000"
        self.day = date(2026, 11, 27)
        self.days = [self.day - timedelta(days=i) for i in range(9, -1, -1)]
        self.prices = [Bar(d, self.code, 10, 11, 9, 10, 100) for d in self.days]

    def test_monday_before_close_holiday_and_incomplete_exchange_calendar(self):
        now = datetime(2026, 11, 30, 14, tzinfo=SHANGHAI)
        days = [now.date()-timedelta(days=i) for i in range(455, -1, -1)]
        rows = [{"calendar_date": str(d), "is_trading_day": str(int(d.weekday() < 5))} for d in days]
        with patch("quant_assistant.update_market._rows", return_value=rows):
            self.assertEqual(_calendar(Mock(), now)[-1], self.day)
            self.assertEqual(_calendar(Mock(), now.replace(hour=15))[-1], now.date())
            rows[-1]["is_trading_day"] = "0"
            self.assertEqual(_calendar(Mock(), now.replace(hour=17))[-1], self.day)
            rows.pop()
            with self.assertRaisesRegex(PriceDataError, "交易日历未完整"):
                _calendar(Mock(), now)

    def test_members_require_full_consistent_dated_snapshot_and_names(self):
        rows = [{"code": f"sh.60{i:04}", "code_name": f"股{i}", "updateDate": str(self.days[-2])}
                for i in range(300)]
        with patch("quant_assistant.update_market._rows", return_value=rows):
            names, stamp = _members(Mock(), self.days)
            self.assertEqual((len(names), stamp), (300, self.days[-2]))
            rows[-1]["updateDate"] = str(self.day)
            with self.assertRaises(PriceDataError):
                _members(Mock(), self.days)
            rows.pop()
            with self.assertRaisesRegex(PriceDataError, "实收 299"):
                _members(Mock(), self.days)

    def test_quotes_accept_ipo_and_suspension_but_reject_missing_day(self):
        halted = Bar(self.day, self.code, 10, 10, 10, 10, 0)
        _check_quotes([self.prices[-2], halted], self.code, set(self.days), self.day)
        for bars in (self.prices[:-1], self.prices[:3]+self.prices[4:], self.prices+self.prices[-1:]):
            with self.assertRaises(PriceDataError):
                _check_quotes(bars, self.code, set(self.days), self.day)

    def test_price_cache_extends_with_overlap_and_redownloads_restatements(self):
        dest = self.folder / "quotes" / f"{self.code}.csv"
        write_bars(dest, self.prices[:-1])
        with patch("quant_assistant.update_market._read_prices", return_value=self.prices[4:]) as fetch:
            result, fetched = _stock_history(None, self.code, self.days[1:], self.folder, lambda m: None)
            self.assertEqual((result, fetched), (self.prices[1:], True))
            fetch.assert_called_once_with(None, [self.code], self.days[4], self.days[-1])
            self.assertFalse(_stock_history(None, self.code, self.days[1:], self.folder, lambda m: None)[1])
            self.assertEqual(fetch.call_count, 1)
        write_bars(dest, self.prices[:-1])
        correction = Bar(self.days[4], self.code, 10, 11, 9, 10.1, 120)
        all_rows = self.prices[1:4] + [correction] + self.prices[5:]
        with patch("quant_assistant.update_market._read_prices",
                   side_effect=[[correction] + self.prices[5:], all_rows]) as fetch:
            result, _ = _stock_history(None, self.code, self.days[1:], self.folder, lambda m: None)
            self.assertEqual(result, all_rows)
            self.assertEqual(fetch.call_args_list[-1].args[2], self.days[1])
        write_bars(dest, self.prices[:-1])
        with patch("quant_assistant.update_market._read_prices", return_value=self.prices[4:-1]):
            with self.assertRaisesRegex(PriceDataError, "完整收盘"):
                _stock_history(None, self.code, self.days[1:], self.folder, lambda m: None)
        self.assertEqual(read_bars(dest), self.prices[:-1])

    def test_archive_preserves_prior_day_and_publishes_empty_rerun_together(self):
        def payload(day):
            return day, {self.code: "测试股票"}, day, self.prices, 0
        counts = {s: 0 for s in (*STRATEGIES, "confirmed")}
        example = {"date": self.day, "strategy": "recovery", "rank": 1, "name": "测试股票", "symbol": self.code}
        progress = Mock()
        with patch("quant_assistant.update_market._market_inputs", return_value=payload(self.day)), \
             patch("quant_assistant.update_market._screen", return_value=([example], {**counts, "recovery": 1})):
            self.assertEqual(run_market_update(self.folder, progress)["total_candidates"], 1)
        old_chart = read_chart(self.folder, str(self.day), "recovery", self.code)
        self.assertTrue(old_chart)
        tomorrow = self.day + timedelta(days=1)
        with patch("quant_assistant.update_market._market_inputs", return_value=payload(tomorrow)), \
             patch("quant_assistant.update_market._screen", side_effect=PriceDataError("财报请求失败")):
            with self.assertRaisesRegex(PriceDataError, "财报"):
                run_market_update(self.folder, progress)
        self.assertEqual({r[0] for r in read_screens(self.folder)}, {str(self.day)})
        with patch("quant_assistant.update_market._market_inputs", side_effect=[payload(tomorrow), payload(self.day)]), \
             patch("quant_assistant.update_market._screen", return_value=([], counts)):
            run_market_update(self.folder, progress)
            self.assertEqual(read_chart(self.folder, str(self.day), "recovery", self.code), old_chart)
            run_market_update(self.folder, progress)
        self.assertIsNone(read_chart(self.folder, str(self.day), "recovery", self.code))
        self.assertEqual(len(list(read_screens(self.folder))), 2 * len(counts))
        with _update_lock(self.folder / ".market-cache"):
            with self.assertRaisesRegex(RuntimeError, "另一个进程"):
                run_market_update(self.folder, progress)

    def test_all_registered_strategies_and_empty_confirmation_are_recorded(self):
        _, counts = _screen(self.folder, self.day, {self.code: "测试股票"}, self.prices, Mock())
        self.assertEqual(counts, dict.fromkeys((*STRATEGIES, "confirmed"), 0))

    def test_existing_cli_snapshot_and_export_registry_survive_live_publication(self):
        old_day = self.prices[-2].date
        old = {"date": old_day, "strategy": "recovery", "rank": 1, "symbol": self.code}
        path = self.folder / "candidates-old.csv"
        store_screen(path, old.keys(), [old], day=old_day, strategies=["recovery"], bars=self.prices)
        old_price = read_chart(self.folder, str(old_day), "recovery", self.code)
        with patch("quant_assistant.update_market._market_inputs",
                   return_value=(self.day, {self.code: "测试股票"}, self.day, self.prices, 0)):
            run_market_update(self.folder, Mock())
        self.assertEqual(managed_exports(self.folder), {path.name})
        self.assertEqual(read_chart(self.folder, str(old_day), "recovery", self.code), old_price)
        self.assertEqual({r[0] for r in read_screens(self.folder)}, {str(old_day), str(self.day)})

    def test_filesystem_without_hard_links_publishes_a_new_archive_in_one_transaction(self):
        op = "pathlib.Path.rename" if os.name == "nt" else "os.link"
        with patch(op, side_effect=OSError(errno.ENOTSUP, "Unsupported operation")), \
             patch("quant_assistant.update_market._market_inputs",
                   return_value=(self.day, {self.code: "测试股票"}, self.day, self.prices, 0)):
            result = run_market_update(self.folder, Mock())
        self.assertEqual(result["total_candidates"], 0)
        self.assertEqual({r[1] for r in read_screens(self.folder)}, {*STRATEGIES, "confirmed"})
