import tempfile
import unittest
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from unittest.mock import patch

from quant_assistant import company_data as cd
from quant_assistant.market_time import SHANGHAI


SYMBOL = "sh.600519"
PERIOD = date(2024, 9, 30)
DAY = date(2024, 11, 1)


def report(source, notice, updated):
    return cd._entry([source, str(PERIOD), notice, updated, 30, 50, 25])


def statement(title, current, prior):
    return (f"<p>{title} 单位：万元</p><table><tr><td>项目</td><td>{current}</td><td>{prior}</td></tr>"
            "<tr><td>一、营业总收入</td><td>150</td><td>100</td></tr>"
            "<tr><td>1.归属于母公司股东的净利润（净亏损以负号填列）</td><td>30</td><td>-20</td></tr></table>")


class CompanyDataTests(unittest.TestCase):
    def test_pacific_previous_evening_uses_shanghai_date_for_signals_reports_and_catalogs(self):
        pacific = datetime(2030, 12, 1, 23, 10, tzinfo=timezone(timedelta(hours=-8)))
        day = date(2030, 12, 2)
        period = date(2030, 9, 30)
        raw = ["定期报告", str(period), "2030-10-29", "2030-12-15", 30, 50, 25]
        self.assertEqual(pacific.astimezone(SHANGHAI).hour, 15)

        def fetch(codes, quarter):
            return {code: [raw] if quarter == period else [] for code in codes}

        with tempfile.TemporaryDirectory() as temp, patch("quant_assistant.market_time.datetime") as clock, \
             patch.object(cd, "_reports", side_effect=fetch) as reports, patch.object(cd, "_catalog", return_value=[]):
            clock.now.side_effect = lambda tz: pacific.astimezone(tz)
            args = ([SYMBOL], [day], Path(temp))
            cd.load_company_data(*args, industries_required=False, filing_targets={(day, SYMBOL)})
            clock.now.assert_called_once_with(SHANGHAI)
            with closing(sqlite3.connect(Path(temp) / "company-v1.sqlite")) as db:
                self.assertEqual(db.execute("SELECT DISTINCT checked FROM reports").fetchall(), [(str(day),)])
                keys = [r[0] for r in db.execute("SELECT key FROM archives")]
                self.assertEqual({k.split(":")[1] for k in keys}, {str(day)})
            reports.reset_mock()
            cd.load_company_data(*args, industries_required=False)
            reports.assert_not_called()
            with self.assertRaisesRegex(ValueError, "不晚于今天"):
                cd.load_company_data([SYMBOL], [day + timedelta(days=1)], Path(temp))

    def test_cache_writer_can_commit_during_a_reader_snapshot(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "data.sqlite"
            with closing(sqlite3.connect(path)) as reader, closing(sqlite3.connect(path)) as writer:
                cd._enable_wal(reader)
                reader.execute("CREATE TABLE evidence(value INTEGER)")
                reader.execute("BEGIN")
                self.assertEqual(reader.execute("SELECT count(*) FROM evidence").fetchone()[0], 0)
                cd._enable_wal(writer)
                writer.execute("PRAGMA busy_timeout=500")
                with writer:
                    writer.execute("INSERT INTO evidence VALUES(1)")
                self.assertEqual(reader.execute("SELECT count(*) FROM evidence").fetchone()[0], 0)
                reader.commit()
                self.assertEqual(reader.execute("SELECT count(*) FROM evidence").fetchone()[0], 1)

    def test_disclosure_day_and_revisions(self):
        days = {date(2024, 10, 28): {}, DAY: {}, date(2024, 10, 29): {}, date(2024, 10, 31): {}}
        formal = report("定期报告", "2024-10-29", "2024-10-31")
        express = report("业绩快报", "2024-10-28", "2024-10-28")
        data = cd.CompanyData(days, {SYMBOL: [formal, express]})
        self.assertEqual(data.asof(date(2024, 10, 28), SYMBOL).status, "missing")
        self.assertEqual(data.asof(date(2024, 10, 29), SYMBOL).source, "业绩快报")
        revised = data.asof(date(2024, 10, 31), SYMBOL)
        self.assertEqual(revised.status, "later_revision")
        self.assertIsNone(revised.improving)
        self.assertIsNone(revised.parent_profit)
        self.assertTrue(data.asof(DAY, SYMBOL).improving)
        self.assertEqual(data.asof(DAY, SYMBOL).revenue_yoy, .5)

    def test_income_is_consolidated_and_cumulative(self):
        standalone = statement("母公司利润表", "2024年前三季度", "2023年前三季度")
        single = statement("合并利润表2024年7—9月", "2024年第三季度", "2023年第三季度")
        ytd = statement("合并年初至报告期末利润表", "2024年前三季度", "2023年前三季度")
        self.assertIsNone(cd._income(standalone + single, PERIOD))
        self.assertEqual(cd._income(single + standalone + ytd, PERIOD), [300000, .5, 2.5])

    def test_original_date_and_amendments(self):
        base = report("定期报告", "2024-10-22", "2025-10-30")
        rows = [["2024-10-22", "/first", "公司：2024年第三季度报告"],
                ["2024-10-30", "/update", "公司：2024年第三季度报告（修订稿）"]]
        correction = [["2024-10-25", "/notice", "关于2024年第三季度报告的更正公告"]]
        self.assertIsNone(cd._document_id(base, date(2024, 10, 28), rows, correction))
        self.assertEqual(cd._document_id(base, DAY, rows, correction), (cd._ARCHIVE + "/update", "2024-10-30"))
        self.assertEqual(cd._document_id(base, date(2024, 10, 25), rows, correction), (cd._ARCHIVE + "/first", "2024-10-22"))

    def test_cache_empty_but_retry_transport_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(cd, "_reports", side_effect=TimeoutError):
                with self.assertRaises(TimeoutError):
                    cd.load_company_data([SYMBOL], [DAY], Path(temp), industries_required=False)
            with patch.object(cd, "_reports", return_value={SYMBOL: []}) as request:
                data = cd.load_company_data([SYMBOL], [DAY], Path(temp), industries_required=False)
                self.assertTrue(request.called)
                self.assertIsNone(data.asof(DAY, SYMBOL).improving)
            with patch.object(cd, "_reports", side_effect=AssertionError("cache miss")):
                cd.load_company_data([SYMBOL], [DAY], Path(temp), industries_required=False)

    def test_financial_subset_keeps_industry_peers_and_does_not_cache_their_reports_as_empty(self):
        peer = "sz.000001"
        peers = {s: ("行业", str(DAY)) for s in (SYMBOL, peer)}
        with tempfile.TemporaryDirectory() as temp, patch.object(cd, "_session"), \
             patch.object(cd, "_industry_snapshot", return_value=peers), \
             patch.object(cd, "_reports", side_effect=lambda codes, period: {s: [] for s in codes}) as fetch:
            data = cd.load_company_data([SYMBOL, peer], [DAY], Path(temp), financial_symbols={SYMBOL})
            self.assertEqual({tuple(c.args[0]) for c in fetch.call_args_list}, {(SYMBOL,)})
            self.assertEqual(data.asof(DAY, peer).industry, "行业")
            self.assertIsNone(data.asof(DAY, peer).improving)
            fetch.reset_mock()
            cd.load_company_data([SYMBOL, peer], [DAY], Path(temp))
            self.assertEqual({tuple(c.args[0]) for c in fetch.call_args_list}, {(peer,)})
