from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from quant_assistant import mainland, update_market
from quant_assistant.prices import PriceDataError
from quant_assistant.signals import Bar


class MainlandTests(unittest.TestCase):
    day = date(2026, 11, 27)
    prior = date(2026, 11, 26)

    def test_sina_truncation_fails_closed_then_retries_and_verified_halt_can_be_cached(self):
        symbol = "bj.920001"
        days = [date(2026, 11, 25), self.prior, self.day]
        def price(day):
            return dict(day=str(day), open=10, high=11, low=9, close=10, volume=100)
        factors = 'var bj920001hfq={"total":1,"data":[{"d":"1900-01-01","f":"1"}]}'
        with TemporaryDirectory() as tmp:
            cache = Path(tmp)
            legacy = cache / (symbol + ".json")
            listed = date(2000, 1, 1)
            legacy.write_text(json.dumps(dict(key=[str(days[0]), str(days[-1]), symbol, str(listed)],
                                             prices=[price(self.day)], factors=factors)))
            verified = [str(days[0]), str(self.day)]
            with patch.object(mainland, "_reference_sessions", return_value=verified), \
                    patch.object(mainland, "_sina_response", side_effect=[json.dumps([price(self.day)]), factors]):
                with self.assertRaisesRegex(PriceDataError, "成交日期不一致"):
                    mainland.sina_window(symbol, days, listed, cache)
            with patch.object(mainland, "_reference_sessions", return_value=verified), \
                    patch.object(mainland, "_sina_response", side_effect=[
                        json.dumps([price(days[0]), price(self.day)]), factors]):
                bars, fetched = mainland.sina_window(symbol, days, listed, cache)
            self.assertTrue(fetched)
            with patch.object(mainland, "_reference_sessions") as ref, patch.object(mainland, "_sina_response") as sina:
                self.assertEqual(mainland.sina_window(symbol, days, listed, cache), (bars, False))
                ref.assert_not_called()
                sina.assert_not_called()
            self.assertIn("1 个", mainland.audit_row(symbol, "示例", "新浪财经", bars, self.day, 3)["coverage_status"])

    def test_listed_count_uses_target_day_and_excludes_a_later_ipo(self):
        def record(code, listing):
            return dict(xxzqdm=code, xxzqjc=code, xxfcbj="2", fxssrq=listing, xxjsrq="20261130")
        pages = [
            [dict(rq="20261127", xxzrlx="B", gpgsjs=1, hqcjzs=1)],
            [dict(number=0, content=[record("920001", "20220525")], lastPage=False, totalPages=2)],
            [dict(number=1, content=[record("920002", "20261130")],
                  lastPage=True, totalElements=2, totalPages=2)],
        ]
        with patch.object(mainland, "build_opener"), patch.object(mainland, "_exchange_post", side_effect=pages):
            names, _, traded = mainland._beijing_members(self.day)
        self.assertEqual((list(names), traded), (["bj.920001"], 1))
        pages[0][0]["gpgsjs"] = 3
        with patch.object(mainland, "build_opener"), patch.object(mainland, "_exchange_post", side_effect=pages):
            with self.assertRaisesRegex(PriceDataError, "日统计"):
                mainland._beijing_members(self.day)

    def test_sparse_prices_use_effective_factor_and_preserve_volume_in_shares(self):
        dates = [date(2026, 11, 25), self.prior, self.day]
        rows = [dict(day="2026-11-25", open="10", high="12", low="9", close="11", volume="32103"),
                dict(day="2026-11-27", open="11", high="12", low="10", close="12", volume="1201")]
        factors = ('var bj920001hfq={"total":3,"data":[{"d":"2026-11-30","f":"3"},'
                   '{"d":"2026-11-27","f":"2"},{"d":"1900-01-01","f":"1"}]}')
        bars = mainland._adjusted_bars("bj.920001", rows, factors, dates, dates[0])
        self.assertEqual([(b.date, b.close, b.volume) for b in bars], [(dates[0], 11, 32103), (self.day, 24, 1201)])
        with self.assertRaises(PriceDataError):
            mainland._adjusted_bars("bj.920001", rows * 2, factors, dates, dates[0])
        with self.assertRaises(PriceDataError):
            mainland._adjusted_bars("bj.920002", rows, factors, dates, dates[0])

    def test_exchange_traded_count_includes_halted_members_without_inventing_bars(self):
        bj1, bj2 = "bj.920001", "bj.920002"
        names, listed = {bj1: "甲", bj2: "乙"}, {bj1: self.prior, bj2: self.prior}
        def window(symbol, *_):
            day = self.day if symbol == bj1 else self.prior
            return [Bar(day, symbol, 10, 11, 9, 10, 100)], True
        with TemporaryDirectory() as root, patch.object(mainland, "sina_window", side_effect=window):
            with patch.object(mainland, "_beijing_members", return_value=(names, listed, 1)):
                members, bars, audit, fetched = mainland.beijing_history(Path(root), [self.prior, self.day], Mock())
                self.assertEqual(set(members), {bj1, bj2})
                self.assertEqual((len(bars), fetched), (2, 2))
                self.assertEqual([r["traded_on_signal_day"] for r in audit], [1, 0])
                self.assertEqual([(r["close_hfq"], r["volume_shares"]) for r in audit], [(10, 100), (None, 0)])
            with patch.object(mainland, "_beijing_members", return_value=(names, listed, 2)):
                with self.assertRaisesRegex(PriceDataError, "交易所公布"):
                    mainland.beijing_history(Path(root), [self.prior, self.day], Mock())

    def test_shanghai_shenzhen_ipo_day_is_recovered_if_primary_adjusted_history_starts_late(self):
        symbol = "sh.688808"
        first = Bar(self.prior, symbol, 10, 11, 9, 10, 50)
        last = Bar(self.day, symbol, 10, 12, 9, 12, 100)
        days = [self.prior, self.day]
        with patch.object(update_market, "_stock_history", return_value=([last], False)), \
                patch.object(update_market, "_listing_date", return_value=self.prior) as listed, \
                patch.object(mainland, "sina_window", return_value=([first, last], True)) as alternative:
            result = update_market._nationwide_history(None, symbol, days, Path("."), Mock(), None)
            self.assertEqual(result, ([first, last], True, "新浪财经", 2))
            alternative.assert_called_once_with(symbol, days, self.prior, Path("sina-hfq"))
            listed.return_value = self.day
            result = update_market._nationwide_history(None, symbol, days, Path("."), Mock(), None)
            self.assertEqual(result, ([last], False, "BaoStock", 1))
            self.assertEqual(alternative.call_count, 1)
