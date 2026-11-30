import errno
import os
import sqlite3
from contextlib import closing, nullcontext
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

from quant_assistant.data import read_bars, write_bars
from quant_assistant.prices import MissingPriceHistory, PriceDataError, UnadjustedHistory
from quant_assistant.signals import Bar, STRATEGIES
from quant_assistant.snapshots import (DATABASE, managed_exports, published_roster, read_chart, read_screens,
                                      snapshot_pool, store_screen)
from quant_assistant.update_market import (SHANGHAI, _all_a_members, _calendar, _check_quotes, _market_inputs, _members,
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

    def test_all_a_uses_dated_ordinary_stock_boards_and_keeps_suspensions(self):
        codes = {"sh.600000", "sh.605001", "sh.688001", "sz.003001", "sz.301001", "sz.302132",
                 "sz.001200", "sz.004999", "sz.309799"}
        others = {"sh.900901", "sh.689009", "sh.510300", "sz.200002", "sz.399001", "bj.920819",
                  "sz.001199", "sz.309800"}
        rows = [{"code": code, "code_name": code, "tradeStatus": "0"} for code in sorted(codes | others)]
        bars = [{"date": str(self.day), "code": code, "tradestatus": "0"} for code in sorted(codes)]
        bs = Mock()
        def source(result, fields, label):
            return rows if "code_name" in fields else bars

        with patch("quant_assistant.update_market._rows", side_effect=source):
            listed, stamp = _all_a_members(bs, self.day)
            self.assertEqual((set(listed), stamp), (codes, self.day))
            bs.query_all_stock.assert_called_once_with(day=str(self.day))
            bs.query_daily_history_k_AStock.assert_called_once_with(date=str(self.day))
            bars[0]["tradestatus"] = "1"
            with self.assertRaisesRegex(PriceDataError, "交易状态不一致"):
                _all_a_members(bs, self.day)
            bars[0]["tradestatus"] = "0"
            bars[0]["code"] = "sh.600004"  # Equal counts can hide a missing and an extra security.
            with self.assertRaisesRegex(PriceDataError, "2 只代码"):
                _all_a_members(bs, self.day)
            rows.append(next(row for row in rows if row["code"] in codes))
            with self.assertRaisesRegex(PriceDataError, "重复"):
                _all_a_members(bs, self.day)
            rows[:] = [r for r in rows if r["code"] == "sz.302132"]
            with self.assertRaisesRegex(PriceDataError, "不完整"):
                _all_a_members(bs, self.day)

    def test_only_verified_current_raw_only_history_can_be_excluded_from_broad_pool(self):
        second = "sz.301001"
        members = {self.code: "测试股票", second: "仅未复权股票"}
        base = "quant_assistant.update_market."
        with patch(base + "_session", return_value=nullcontext(Mock())), \
             patch(base + "_calendar", return_value=self.days), \
             patch(base + "_all_a_members", return_value=(members, self.day)), \
             patch(base + "_members", return_value=(members, self.day)), \
             patch(base + "_stock_history") as history:
            raw = UnadjustedHistory(second, self.days[0], self.day, self.day)
            history.side_effect = [(self.prices, False), raw]
            _, listed, _, bars, downloaded = _market_inputs(self.folder, None, Mock(), "all_a")
            self.assertEqual((listed, bars, downloaded), (members, self.prices, 1))
            report = self.folder / ".market-cache" / f"excluded-{self.day}.csv"
            self.assertIn(second, report.read_text(encoding="utf-8-sig"))
            for pool, error in (("hs300", raw), ("all_a", MissingPriceHistory("空响应")),
                                ("all_a", UnadjustedHistory(second, self.days[0], self.day, self.days[-2]))):
                history.side_effect = [(self.prices, False), error]
                with self.subTest(pool=pool, error=error), self.assertRaises(PriceDataError):
                    _market_inputs(self.folder, None, Mock(), pool)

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

    def test_failed_same_day_refresh_preserves_roster_and_rejects_wrong_pool(self):
        quantity = 100
        def inputs(directory, now, progress, pool, staging):
            (staging / "universe.csv").write_text(
                f"symbol,exchange,traded_on_signal_day,volume_shares\n{self.code},sh,1,{quantity}\n",
                encoding="utf-8-sig")
            return self.day, {self.code: "示例"}, self.day, self.prices, 0

        def publish():
            run_market_update(self.folder, Mock(), pool="mainland_a")

        with patch("quant_assistant.update_market._market_inputs", side_effect=inputs) as fetch:
            publish()
            day = str(self.day)
            old = published_roster(self.folder, day)
            self.assertIn(b",100", old)
            self.assertEqual(snapshot_pool(self.folder), "mainland_a")
            with self.assertRaisesRegex(ValueError, "此目录属于"):
                run_market_update(self.folder, Mock(), pool="hs300")
            self.assertEqual(fetch.call_count, 1)
            quantity = 200
            with patch("quant_assistant.update_market._screen", side_effect=PriceDataError("筛选失败")):
                with self.assertRaises(PriceDataError):
                    publish()
            self.assertEqual(published_roster(self.folder, day), old)
            with closing(sqlite3.connect(self.folder / DATABASE)) as db, db:
                db.execute("CREATE TRIGGER fail BEFORE INSERT ON screens BEGIN SELECT RAISE(ABORT,'test'); END")
            with self.assertRaises(sqlite3.IntegrityError):
                publish()
            self.assertEqual(published_roster(self.folder, day), old)
            with closing(sqlite3.connect(self.folder / DATABASE)) as db, db:
                db.execute("DROP TRIGGER fail")
            publish()
            self.assertIn(b",200", published_roster(self.folder, day))
            totals = {}
            self.assertEqual(len(list(read_screens(self.folder, coverage=totals))), 7)
            self.assertEqual(totals[day], dict(sh=1, sz=0, bj=0, traded=1))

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
