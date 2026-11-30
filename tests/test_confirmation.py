import unittest
from datetime import date, timedelta
from types import SimpleNamespace

from quant_assistant.company_data import CompanyData, Evidence
from quant_assistant.confirmation import factor_rows, selections
from quant_assistant.confirmation_study import _comparison, _period_outcomes
from quant_assistant.signals import Bar


class ConfirmationTests(unittest.TestCase):
    def setUp(self):
        self.day = date(2025, 3, 3)
        self.codes = ["sh.60000" + str(i) for i in range(8)]
        self.window = []
        for offset in range(21):
            session = {}
            for i, c in enumerate(self.codes):
                close = 10 * (1 + [1.0, .1, .2, .3, -.5, -.3, -.2, .22][i] * offset / 20)
                session[c] = Bar(self.day - timedelta(days=20-offset), c, close, close, close, close, 100)
            self.window.append(session)
        mapping = {c: ("A" if i < 4 else "B", self.day) for i, c in enumerate(self.codes)}
        self.store = CompanyData({self.day: mapping}, {c: [] for c in self.codes})

    def test_candidate_excluded_from_both_medians_and_thin_peers_unknown(self):
        inactive = "sz.000099"
        for session in self.window:
            day = next(iter(session.values())).date
            session[inactive] = Bar(day, inactive, 10, 10, 10, 10, 0)
        rows = factor_rows(self.window, self.day, self.store, self.codes)
        first = rows[self.codes[0]]
        self.assertAlmostEqual(first["industry_excess"], .2 - .1)
        self.assertEqual(first["peer_count"], 3)
        self.assertIs(first["industry_pass"], True)
        self.assertIsNone(first["financial_pass"])
        del self.window[3][self.codes[1]]
        thin = factor_rows(self.window, self.day, self.store, self.codes[:1])[self.codes[0]]
        self.assertEqual(thin["peer_count"], 2)
        self.assertIsNone(thin["industry_pass"])
        with self.assertRaises(ValueError):
            factor_rows(self.window, self.day - timedelta(days=1), self.store, self.codes)

    def test_gate_filters_entire_price_ranking_before_truncating(self):
        filing = Evidence(status="ok", period=date(2024, 12, 31), published=date(2025, 2, 2),
                          updated=date(2025, 2, 2), source="定期报告", revenue_yoy=.1, profit_yoy=.2, parent_profit=10)
        self.store.reports[self.codes[0]] = [filing]
        order = [self.codes[-1], self.codes[0]]
        picks, _, _ = selections(self.window, self.day, self.store, 1,
                                 ranked=[SimpleNamespace(symbol=c) for c in order])
        self.assertEqual(picks["improved"], order[:1])
        self.assertEqual(picks["confirmed"], order[1:])
        self.assertEqual(picks["covered"], order[1:])

    def test_paired_dates_omit_no_signal_and_measures_have_distinct_denominators(self):
        dates = []
        for a, b in [(None, 1.0), (0.5, 0.25), (1.0, 0.0), (0.0, None)]:
            dates.append({"strategies": {"confirmed": {"continued_rate": a}, "pool": {"continued_rate": b}}})
        row = _comparison(dates, "pool")
        self.assertEqual(row["periods"], 2)
        self.assertEqual(row["delta"], .625)
        self.assertIsNone(row["ci_low"])
        paths = {"a": (0.02, None, -0.04, None), "b": (-0.01, .1, .16, False)}
        result = _period_outcomes(["a", "b", "c"], paths, 0.0)
        self.assertEqual([result[k] for k in ("selected", "measured", "relapses", "day5_winners")], [3, 1, 1, 1])
        self.assertAlmostEqual(result["excess"], .06)
