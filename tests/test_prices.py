from contextlib import redirect_stderr
from datetime import date
from io import StringIO
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from quant_assistant.prices import DAILY_FIELDS, PriceDataError, fetch_hs300, fetch_prices


START = date(2024, 1, 2)
END = date(2024, 1, 5)


class Result:
    def __init__(self, fields, rows, *, final_error="0"):
        self.fields = fields.split(",")
        self.error_code = "0"
        self.error_msg = "provider message"
        self.rows = iter(rows)
        self.final_error = final_error

    def next(self):
        self.row = next(self.rows, None)
        if self.row is None:
            self.error_code = self.final_error
        return self.row is not None

    def get_row_data(self):
        return self.row


def price_row(symbol="sh.600000", day="2024-01-02", status="1", adjustment="1"):
    return [day, symbol, "13", "14", "10", "11.25", "700", adjustment, status]


class PriceTests(unittest.TestCase):
    def setUp(self):
        self.sdk = Mock()
        self.sdk.login.return_value.error_code = "0"
        patched = patch.dict(sys.modules, {"baostock": self.sdk})
        patched.start()
        self.addCleanup(patched.stop)

    def test_requests_daily_backward_adjustment_and_preserves_suspensions(self):
        self.sdk.query_history_k_data_plus.return_value = Result(
            DAILY_FIELDS, [price_row(), price_row(day="2024-01-03", status="0")],
        )
        bars = fetch_prices(["SH.600000", "sh.600000"], START, END)
        self.sdk.query_history_k_data_plus.assert_called_once_with(
            "sh.600000", DAILY_FIELDS, start_date="2024-01-02", end_date="2024-01-05",
            frequency="d", adjustflag="1",
        )
        self.assertEqual([(bar.close, bar.volume) for bar in bars], [(11.25, 700), (11.25, 0)])
        self.sdk.logout.assert_called_once()

    def test_empty_result_for_second_stock_aborts_batch(self):
        self.sdk.query_history_k_data_plus.side_effect = [
            Result(DAILY_FIELDS, [price_row()]), Result(DAILY_FIELDS, []),
        ]
        with self.assertRaisesRegex(PriceDataError, "sz.000001"):
            fetch_prices(["sh.600000", "sz.000001"], START, END)
        self.sdk.logout.assert_called_once()

    def test_only_adjusted_suffix_is_returned_and_removed_dates_are_reported(self):
        rows = [price_row(day=f"2024-01-0{i}", adjustment="3" if i < 4 else "1")
                for i in (2, 3, 4, 5)]
        self.sdk.query_history_k_data_plus.return_value = Result(DAILY_FIELDS, rows)
        with redirect_stderr(StringIO()) as report:
            bars = fetch_prices(["sh.600000"], START, END)
        self.assertEqual([b.date.day for b in bars], [4, 5])
        self.assertIn("sh.600000 已剔除 2024-01-02 至 2024-01-03 的 2 行", report.getvalue())

    def test_unadjusted_only_mixed_or_unordered_records_fail(self):
        raw = price_row(day="2024-01-03", adjustment="3")
        early = price_row(day="2024-01-02")
        late = price_row(day="2024-01-04")
        invalid_raw = raw.copy()
        invalid_raw[2] = "NaN"
        for rows in ([raw], [early, raw, late], [early, raw], [raw, early],
                     [raw, raw, late], [invalid_raw, late]):
            self.sdk.query_history_k_data_plus.return_value = Result(DAILY_FIELDS, rows)
            with self.subTest(rows=rows), self.assertRaises(PriceDataError):
                fetch_prices(["sh.600000"], START, END)

    def test_expired_session_restarts_only_incomplete_symbol(self):
        second = price_row("sz.000001")
        self.sdk.query_history_k_data_plus.side_effect = [
            Result(DAILY_FIELDS, [price_row()]),
            Result(DAILY_FIELDS, [second], final_error="10001001"),
            Result(DAILY_FIELDS, [second, price_row("sz.000001", day="2024-01-03")]),
        ]
        observed = fetch_prices(["sh.600000", "sz.000001"], START, END)
        self.assertEqual([(b.symbol, b.date) for b in observed], [
            ("sh.600000", START), ("sz.000001", START), ("sz.000001", date(2024, 1, 3)),
        ])
        self.assertEqual(self.sdk.login.call_count, 2)
        self.assertEqual([c.args[0] for c in self.sdk.query_history_k_data_plus.call_args_list],
                         ["sh.600000", "sz.000001", "sz.000001"])

    def test_persistent_socket_error_aborts_after_two_reconnections(self):
        self.sdk.query_history_k_data_plus.side_effect = [
            Result(DAILY_FIELDS, [price_row()], final_error="10002007") for _ in range(3)
        ]
        with self.assertRaisesRegex(PriceDataError, "10002007"):
            fetch_prices(["sh.600000"], START, END)
        self.assertEqual(self.sdk.query_history_k_data_plus.call_count, 3)
        self.assertEqual(self.sdk.login.call_count, 3)

    def test_login_and_reconnect_bound_reads_and_treat_eof_as_network_error(self):
        context = SimpleNamespace(default_socket=None)
        first, second = Mock(), Mock()
        first.recv.return_value = b""
        second.recv.return_value = b"response"
        sockets = iter([first, second])

        def login():
            context.default_socket = next(sockets)
            return SimpleNamespace(error_code="0")

        def query(*args, **kwargs):
            try:
                self.assertEqual(context.default_socket.recv(8192), b"response")
            except ConnectionError:  # SDK translates a failed recv to 10002007.
                return SimpleNamespace(error_code="10002007", error_msg="网络接收错误")
            return Result(DAILY_FIELDS, [price_row()])

        self.sdk.login.side_effect = login
        self.sdk.query_history_k_data_plus.side_effect = query
        with patch.dict(sys.modules, {"baostock.common.context": context}):
            self.assertEqual(len(fetch_prices(["sh.600000"], START, END)), 1)
        first.settimeout.assert_called_once_with(30.0)
        second.settimeout.assert_called_once_with(30.0)
        self.assertEqual(self.sdk.login.call_count, 2)

    def test_sdk_lost_next_page_retries_even_without_error_code(self):
        partial = Result(DAILY_FIELDS, [price_row()])
        partial.data = [price_row()]
        partial.per_page_count = "1"
        self.sdk.query_history_k_data_plus.side_effect = [
            partial, Result(DAILY_FIELDS, [price_row(), price_row(day="2024-01-03")]),
        ]
        observed = fetch_prices(["sh.600000"], START, END)
        self.assertEqual([b.date for b in observed], [START, date(2024, 1, 3)])
        self.assertEqual(self.sdk.login.call_count, 2)

    def test_invalid_inputs_do_not_contact_provider(self):
        for symbols, start, end in [([], START, END), (["sh.000001"], START, END),
                                    (["sh.600000"], END, START)]:
            with self.subTest(symbols=symbols, start=start), self.assertRaises(ValueError):
                fetch_prices(symbols, start, end)
        self.sdk.login.assert_not_called()

    def test_rejects_inconsistent_provider_prices(self):
        for index, value in [(0, "2025-01-01"), (1, "sz.000001"), (4, "15"), (5, "NaN"),
                             (6, "-100"), (7, "2"), (8, "unknown")]:
            row = price_row()
            row[index] = value
            self.sdk.query_history_k_data_plus.return_value = Result(DAILY_FIELDS, [row])
            with self.subTest(index=index), self.assertRaises(PriceDataError):
                fetch_prices(["sh.600000"], START, END)
        self.assertEqual(self.sdk.query_history_k_data_plus.call_count, 7)

    def test_hs300_uses_historical_snapshot_and_deduplicates(self):
        member = ["2024-01-02", "sh.600000", "浦发银行"]
        self.sdk.query_hs300_stocks.return_value = Result(
            "updateDate,code,code_name", [member, member],
        )
        self.sdk.query_history_k_data_plus.return_value = Result(DAILY_FIELDS, [price_row()])
        self.assertEqual(len(fetch_hs300(START, END)), 1)
        self.sdk.query_hs300_stocks.assert_called_once_with(date=END.isoformat())
        self.sdk.query_history_k_data_plus.assert_called_once()
        self.sdk.login.assert_called_once()
        self.sdk.logout.assert_called_once()

    def test_invalid_or_unavailable_hs300_snapshot_aborts(self):
        for rows, error in [([], "0"), ([["2025-01-01", "sh.600000"]], "0"),
                            ([["2024-01-01", "sh.600000"]], "10002007"),
                            ([["2024-01-01", "sh.600000"], ["2024-01-02", "sz.000001"]], "0")]:
            self.sdk.query_hs300_stocks.return_value = Result("updateDate,code", rows, final_error=error)
            with self.subTest(rows=rows, error=error), self.assertRaises(PriceDataError):
                fetch_hs300(START, END)
        self.sdk.query_history_k_data_plus.assert_not_called()

    def test_hs300_freezes_pool_before_price_window(self):
        pool_date = date(2023, 12, 29)
        self.sdk.query_hs300_stocks.return_value = Result(
            "updateDate,code", [["2023-12-25", "sh.600000"]],
        )
        self.sdk.query_history_k_data_plus.return_value = Result(DAILY_FIELDS, [price_row()])
        self.assertEqual(len(fetch_hs300(START, END, pool_date=pool_date)), 1)
        self.sdk.query_hs300_stocks.assert_called_once_with(date=pool_date.isoformat())
        self.sdk.query_history_k_data_plus.assert_called_once_with(
            "sh.600000", DAILY_FIELDS, start_date=START.isoformat(), end_date=END.isoformat(),
            frequency="d", adjustflag="1",
        )

    def test_hs300_rejects_later_pool_or_snapshot(self):
        with self.assertRaises(ValueError):
            fetch_hs300(START, END, pool_date=date(2024, 1, 6))
        self.sdk.login.assert_not_called()
        self.sdk.query_hs300_stocks.return_value = Result(
            "updateDate,code", [["2024-01-03", "sh.600000"]],
        )
        with self.assertRaises(PriceDataError):
            fetch_hs300(START, END, pool_date=START)
        self.sdk.query_history_k_data_plus.assert_not_called()
