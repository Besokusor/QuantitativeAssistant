from datetime import datetime, timedelta
from io import BytesIO
import json
import os
import unittest
from unittest.mock import patch

from quant_assistant.intraday import QuoteService, QuoteUnavailable, _parse, _present
from quant_assistant.market_time import SHANGHAI


NOW = datetime(2026, 11, 30, 14, 30, tzinfo=SHANGHAI)


def payload(symbol="sh.600519", *, stamp=NOW, edits=None):
    market, code = symbol.split(".")
    types = {"sh": "GP-A-KCB" if code.startswith("688") else "GP-A", "sz": "GP-A-CYB", "bj": "GP"}
    volume = "12345" if types[market] == "GP-A-KCB" else "123"
    row = [""] * 83
    fields = {
        0: {"sh": "1", "sz": "51", "bj": "62"}[market], 1: "示例股票", 2: code,
        3: "10.35", 4: "10.00", 5: "10.20", 30: stamp.strftime("%Y%m%d%H%M%S"),
        33: "10.50", 34: "10.01", 35: f"10.35/{volume}/126000", 36: volume,
        61: types[market], 82: "CNY",
    }
    for i, value in (fields | (edits or {})).items():
        row[i] = value
    return f'v_{market}{code}="{"~".join(row)}";\n'


class IntradayTests(unittest.TestCase):
    def setUp(self):
        source = patch.dict(os.environ, {"QUANT_QUOTE_SOURCE": "tencent"})
        source.start()
        self.addCleanup(source.stop)

    def test_per_market_volume_units_and_percent_points(self):
        for code, lots in (("sh.600519", 123), ("sh.688981", 123.45), ("sz.300750", 123), ("bj.920001", 123)):
            with self.subTest(code=code):
                quote = _parse(code, payload(code), NOW)
                self.assertEqual(quote["volume_lots"], lots)
                self.assertEqual(quote["turnover_yuan"], 126000)
                self.assertEqual(quote["as_of"], NOW.isoformat())
                self.assertEqual((quote["price"], quote["change"], quote["change_pct"]), (10.35, 0.35, 3.5))

    def test_excludes_indices_b_shares_and_retired_beijing_codes(self):
        with patch("quant_assistant.intraday._download") as download:
            for symbol in ("sh.000001", "sz.399001", "sh.900901", "sz.200012", "bj.835185", "sh.600519,sz.000001"):
                with self.subTest(symbol=symbol), self.assertRaises(ValueError):
                    QuoteService().get(symbol)
            download.assert_not_called()
        for edits in ({0: "62"}, {2: "688981"}, {61: "ZS"}, {61: "GP-B"}, {82: "USD"}):
            with self.subTest(edits=edits), self.assertRaises(QuoteUnavailable):
                _parse("sh.600519", payload(edits=edits), NOW)
        with self.assertRaises(QuoteUnavailable):
            _parse("sh.600519", payload("sz.000001"), NOW)

    def test_rejects_future_timestamp_and_unexpected_unit_changes(self):
        with self.assertRaises(QuoteUnavailable):
            _parse("sh.600519", payload(stamp=NOW + timedelta(minutes=5)), NOW)
        with self.assertRaises(QuoteUnavailable):
            _parse("sh.600519", payload(edits={35: "10.35/123/1260"}), NOW)

    def test_zero_volume_does_not_expose_previous_close_as_a_trade(self):
        edits = {3: "10.00", 5: "0.00", 33: "0.00", 34: "0.00", 35: "10.00/0/0", 36: "0"}
        quote = _present(_parse("sh.600519", payload(edits=edits), NOW), NOW, "")
        self.assertIsNone(quote["price"])
        self.assertIsNone(quote["change_pct"])
        self.assertEqual(quote["previous_close"], 10)
        self.assertIn("暂无成交", quote["note"])

    def test_lunch_close_and_older_dates(self):
        for stamp, clock, stale in ((NOW.replace(hour=11), NOW.replace(hour=12), False),
                                    (NOW.replace(hour=15, minute=0), NOW.replace(hour=20), False),
                                    (NOW, NOW + timedelta(minutes=3), True), (NOW, NOW + timedelta(days=1), True)):
            with self.subTest(stamp=stamp, clock=clock):
                quote = _parse("sh.600519", payload(stamp=stamp), clock)
                self.assertEqual(_present(quote, clock, "")["stale"], stale)

    def test_cache_throttles_and_failed_refresh_preserves_provider_time(self):
        service = QuoteService()
        stamp = datetime.now(SHANGHAI) - timedelta(seconds=4)
        with patch("quant_assistant.intraday.monotonic", return_value=100) as clock, \
                patch("quant_assistant.intraday._download", side_effect=[payload(stamp=stamp), OSError(), OSError()]) as fetch:
            first = service.get("SH.600519")
            self.assertEqual(service.get("sh.600519"), first)
            self.assertEqual(fetch.call_count, 1)
            clock.return_value = 111
            fallback = service.get("sh.600519")
            self.assertTrue(fallback["stale"])
            self.assertEqual(first["fetched_at"], fallback["fetched_at"])
            self.assertEqual(first["as_of"], fallback["as_of"])
            clock.return_value = 2000
            with self.assertRaises(QuoteUnavailable):
                service.get("sh.600519")

    def test_malformed_response_raises_and_missing_quote_is_throttled(self):
        with patch("quant_assistant.intraday._download", return_value='v_pv_none_match="1";') as fetch:
            service = QuoteService()
            for _ in range(2):
                with self.assertRaises(QuoteUnavailable):
                    service.get("bj.920998")
            self.assertEqual(fetch.call_count, 1)

    def test_older_response_cannot_replace_newer_cached_quote(self):
        service = QuoteService()
        stamp = datetime.now(SHANGHAI)
        with patch("quant_assistant.intraday.monotonic", return_value=10) as clock, \
                patch("quant_assistant.intraday._download", side_effect=[
                    payload(stamp=stamp), payload(stamp=stamp - timedelta(minutes=3))]):
            first = service.get("sh.600519")
            clock.return_value = 25
            second = service.get("sh.600519")
            self.assertEqual(second["as_of"], first["as_of"])
            self.assertTrue(second["stale"])


class TushareTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"QUANT_QUOTE_SOURCE": "tushare", "TUSHARE_TOKEN": "test-only"})
        env.start()
        self.addCleanup(env.stop)
        self.stamp = (datetime.now(SHANGHAI) - timedelta(seconds=3)).replace(microsecond=0)
        self.row = {"trade_time": self.stamp.strftime("%Y-%m-%d %H:%M:%S"), "close": 10.35, "vol": 12345,
                    "ts_code": "920001.BJ", "open": 10.2, "high": 10.5, "low": 10.01,
                    "name": "示例", "amount": 126000, "pre_close": 10.00}

    def response(self, **changes):
        row = self.row | changes
        return BytesIO(json.dumps({"code": 0, "data": {"fields": list(row), "items": [list(row.values())]}}).encode())

    def test_single_symbol_official_https_contract_and_units(self):
        with patch("quant_assistant.intraday.urlopen", return_value=self.response()) as upstream:
            q = QuoteService().get("bj.920001")
        request = upstream.call_args.args[0]
        self.assertEqual((request.full_url, request.get_method()), ("https://api.tushare.pro", "POST"))
        sent = json.loads(request.data)
        self.assertEqual(sent["api_name"], "rt_k")
        self.assertEqual(sent["params"], {"ts_code": "920001.BJ"})
        self.assertIn("trade_time", sent["fields"].split(","))
        self.assertEqual(sent["token"], "test-only")
        self.assertEqual((q["source"], q["symbol"], q["as_of"]), ("Tushare Pro rt_k", "bj.920001", self.stamp.isoformat()))
        self.assertEqual((q["price"], q["change_pct"], q["volume_lots"], q["turnover_yuan"]), (10.35, 3.5, 123.45, 126000))
        self.assertNotIn("test-only", json.dumps(q))

    def test_requires_confirmed_provider_trade_date_and_symbol(self):
        for fields in ({"trade_time": None}, {"trade_time": "14:30:00"}, {"trade_time": "2026-11-30"},
                       {"trade_time": (datetime.now(SHANGHAI) + timedelta(days=1)).isoformat()},
                       {"ts_code": "920002.BJ"}):
            with self.subTest(fields=fields), patch("quant_assistant.intraday.urlopen", return_value=self.response(**fields)):
                with self.assertRaises(QuoteUnavailable):
                    QuoteService().get("bj.920001")
        for stamp in (self.stamp.strftime("%Y%m%d%H%M%S"), self.stamp.isoformat()):
            with self.subTest(stamp=stamp), patch("quant_assistant.intraday.urlopen", return_value=self.response(trade_time=stamp)):
                self.assertEqual(QuoteService().get("bj.920001")["as_of"], self.stamp.isoformat())

    def test_permission_errors_hide_upstream_messages_and_never_query_tencent(self):
        for code in (2002, 40101, -1):
            reply = {"code": code, "msg": "raw response repeated test-only", "data": None}
            with self.subTest(code=code), patch("quant_assistant.intraday.urlopen", return_value=BytesIO(json.dumps(reply).encode())), \
                    patch("quant_assistant.intraday._download") as tencent:
                with self.assertRaises(QuoteUnavailable) as result:
                    QuoteService().get("bj.920001")
                self.assertNotIn("test-only", str(result.exception))
                self.assertIn("Tushare Pro", str(result.exception))
                if code in (2002, 40101):
                    self.assertIn("权限", str(result.exception))
                tencent.assert_not_called()

    def test_missing_credential_and_unrecognized_source_fail_without_a_request(self):
        for source in ("tushare", "unknown"):
            with self.subTest(source=source), patch.dict(os.environ, {"TUSHARE_TOKEN": "", "QUANT_QUOTE_SOURCE": source}), \
                    patch("quant_assistant.intraday.urlopen") as upstream:
                with self.assertRaises(QuoteUnavailable):
                    QuoteService().get("bj.920001")
                upstream.assert_not_called()

    def test_token_alone_does_not_enable_tushare(self):
        with patch.dict(os.environ, {"QUANT_QUOTE_SOURCE": ""}), \
                patch("quant_assistant.intraday.urlopen", return_value=BytesIO(payload(stamp=self.stamp).encode("gb18030"))) as upstream:
            q = QuoteService().get("sh.600519")
            self.assertEqual(q["source"], "腾讯自选股")
        request = upstream.call_args.args[0]
        self.assertEqual(request.full_url, "https://qt.gtimg.cn/q=sh600519")
        self.assertIsNone(request.data)


if __name__ == "__main__":
    unittest.main()
