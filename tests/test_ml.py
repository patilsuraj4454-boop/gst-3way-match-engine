import json
import unittest
from pathlib import Path

from gst_match import duplicate_similarity, reconcile, score_invoice

ROOT = Path(__file__).resolve().parent.parent


def sample_result():
    po = json.loads((ROOT / "samples/po.json").read_text())
    grn = json.loads((ROOT / "samples/grn.json").read_text())
    invoice = (ROOT / "samples/invoice.txt").read_text()
    return reconcile(po, grn, invoice)


class TestMl(unittest.TestCase):
    def test_clean_invoice_low_risk(self):
        result = score_invoice(sample_result(), {"vendor": "Acme", "total": 53100}, [])
        self.assertLess(result["anomaly_score"], 0.5)
        self.assertEqual(result["risk_band"], "low")

    def test_duplicate_detection(self):
        invoice = {
            "invoice_no": "INV-99", "vendor": "Acme", "total": 53100,
            "description": "computer hardware supply",
        }
        history = [{
            "invoice_no": "INV-10", "vendor": "Acme", "total": 53100,
            "description": "computer hardware supply",
        }]
        result = duplicate_similarity(invoice, history)
        self.assertTrue(result["likely_duplicate"])
        self.assertGreater(result["max_similarity"], 0.8)

    def test_different_invoice_not_duplicate(self):
        invoice = {"invoice_no": "A1", "vendor": "Acme", "total": 1000, "description": "paper"}
        history = [{"invoice_no": "B2", "vendor": "Other", "total": 90000, "description": "machinery rental"}]
        self.assertFalse(duplicate_similarity(invoice, history)["likely_duplicate"])

    def test_anomalous_result_high_risk(self):
        bad = {
            "status": "EXCEPTION",
            "computed": {"total": 100000},
            "issues": [
                {"code": "GST_MISMATCH", "severity": "error"},
                {"code": "RATE_OVERCHARGE", "severity": "error"},
                {"code": "QTY_MISMATCH", "severity": "warning"},
            ],
            "lines": [{
                "rate_po": 500, "rate_invoice": 800,
                "qty_received": 90, "qty_invoiced": 120,
            }],
        }
        invoice = {"vendor": "Acme", "total": 100000, "description": "hardware"}
        history = [dict(invoice) for _ in range(4)]
        result = score_invoice(bad, invoice, history)
        self.assertGreater(result["anomaly_score"], 0.5)
        self.assertTrue(result["reasons"])
        self.assertGreaterEqual(result["model"]["training_accuracy"], 0.8)


if __name__ == "__main__":
    unittest.main()
