import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from quant_assistant.portable import PAYLOAD_TAG, bundled_snapshot, export_dashboard, snapshot_chart
from quant_assistant.signals import STRATEGIES


class PortableTests(unittest.TestCase):
    def test_sample_has_studies_and_market_calendar_for_every_candidate(self):
        sample = bundled_snapshot()
        report = sample["dashboard"]
        self.assertTrue(report["snapshot_label"])
        self.assertEqual(len(report["gate_study"]), 240)
        self.assertEqual(len(report["factor_validation"]["panels"]), 2)
        self.assertEqual(set(report["runs"][report["dates"][0]]), {*STRATEGIES, "confirmed"})
        for candidate in report["candidates"]:
            chart = snapshot_chart(sample, candidate["symbol"], candidate["date"], candidate["strategy"])
            self.assertEqual(len(chart["points"]), 252)
            self.assertEqual(chart["points"][-1][0], candidate["date"])

    def test_export_keeps_imported_names_text_and_does_not_merge_sample_candidates(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            path = folder / "candidates-custom.csv"
            path.write_text("date,symbol,strategy,rank,name\n2026-06-01,TEST,recovery,1,</script>Hello\n",
                            encoding="utf-8")
            output = folder / "result.html"
            export_dashboard(folder, output)
            page = output.read_text(encoding="utf-8")
            raw = page.split(PAYLOAD_TAG, 1)[1].split("</script>", 1)[0]
            snapshot = json.loads(raw)
            rows = snapshot["dashboard"]["candidates"]
            self.assertEqual([r["name"] for r in rows], ["</script>Hello"])
            self.assertNotIn('<script src="/app.js"', page)
            self.assertEqual(snapshot_chart(snapshot, "TEST", "2026-06-01", "recovery")["points"], [])
