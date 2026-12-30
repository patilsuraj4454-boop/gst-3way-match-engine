"""Tests for multi-line matching, GST split, validation, and reporting."""

import contextlib
import io
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gst_match import parse_amount_in_words, parse_text, reconcile, render_text
from gst_match import validate_gstin
from gst_match.cli import main as cli_main

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def codes(result):
    return {issue["code"] for issue in result["issues"]}


def multiline_po(**overrides):
    po = {
        "po_no": "PO-202",
        "po_date": "2026-01-05",
        "vendor": "Acme Traders Pvt Ltd",
        "vendor_gstin": "27AAPFU0939F1ZV",
        "vendor_state": "27",
        "place_of_supply": "27",
        "items": [
            {"sku": "KB-1", "description": "Keyboard", "hsn": "8471",
             "qty": 10, "rate": 1000, "gst_rate": 18},
            {"sku": "MS-2", "description": "Mouse", "hsn": "8471",
             "qty": 20, "rate": 500, "gst_rate": 18},
        ],
    }
    po.update(overrides)
    return po


def multiline_invoice(**overrides):
    invoice = {
        "po_no": "PO-202",
        "invoice_no": "INV-202",
        "invoice_date": "2026-01-12",
        "vendor": "Acme Traders",
        "gstin": "27AAPFU0939F1ZV",
        "vendor_state": "MH",
        "place_of_supply": "Maharashtra",
        "items": [
            {"sku": "KB-1", "description": "Keyboard", "hsn": "8471",
             "qty": 10, "rate": 1000, "gst_rate": 18},
            {"sku": "MS-2", "description": "Mouse", "hsn": "8471",
             "qty": 20, "rate": 500, "gst_rate": 18},
        ],
        "taxable": 20000,
        "cgst": 1800,
        "sgst": 1800,
        "total": 23600,
        "amount_in_words": "Rupees Twenty Three Thousand Six Hundred Only",
    }
    invoice.update(overrides)
    return invoice


def partial_grn():
    """Two receipts: mice arrive 12 + 8 against an order of 20."""
    return {
        "po_no": "PO-202",
        "receipts": [
            {"grn_no": "GRN-1", "items": [
                {"sku": "KB-1", "qty_received": 10},
                {"sku": "MS-2", "qty_received": 12},
            ]},
            {"grn_no": "GRN-2", "items": [
                {"sku": "MS-2", "qty_received": 8},
            ]},
        ],
    }


class MultiLineMatchTest(unittest.TestCase):
    def test_multiline_intra_state_match_with_cumulative_grn(self):
        result = reconcile(multiline_po(), partial_grn(), multiline_invoice())
        self.assertEqual(result["status"], "MATCH")
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["computed"]["taxable"], 20000.0)
        self.assertEqual(result["computed"]["cgst"], 1800.0)
        self.assertEqual(result["computed"]["sgst"], 1800.0)
        self.assertEqual(result["computed"]["igst"], 0.0)
        self.assertEqual(result["computed"]["tax_type"], "INTRA_STATE")
        self.assertEqual(result["computed"]["total"], 23600.0)
        self.assertEqual(len(result["lines"]), 2)

    def test_multiline_sample_files_match(self):
        result = reconcile(
            os.path.join(ROOT, "samples", "po_multiline.json"),
            os.path.join(ROOT, "samples", "grn_multiline.json"),
            os.path.join(ROOT, "samples", "invoice_multiline.json"),
        )
        self.assertEqual(result["status"], "MATCH")

    def test_line_matched_by_hsn_and_description_without_sku(self):
        po = multiline_po()
        for item in po["items"]:
            del item["sku"]
        invoice = multiline_invoice()
        for item in invoice["items"]:
            del item["sku"]
        grn = {"po_no": "PO-202", "items": [
            {"description": "Keyboard", "hsn": "8471", "qty_received": 10},
            {"description": "Mouse", "hsn": "8471", "qty_received": 20},
        ]}
        result = reconcile(po, grn, invoice)
        self.assertEqual(result["status"], "MATCH")

    def test_unmatched_invoice_line_and_qty_over_po(self):
        invoice = multiline_invoice(total=23600 + 1180)
        invoice["items"] = invoice["items"] + [
            {"sku": "XX-9", "description": "Cable", "hsn": "8544",
             "qty": 2, "rate": 500, "gst_rate": 18},
        ]
        result = reconcile(multiline_po(), partial_grn(), invoice)
        self.assertIn("LINE_NOT_ON_PO", codes(result))
        self.assertEqual(result["status"], "EXCEPTION")

    def test_partial_invoice_is_info_only(self):
        invoice = multiline_invoice(
            items=[multiline_invoice()["items"][0]],
            taxable=10000, cgst=900, sgst=900, total=11800,
            amount_in_words="Rupees Eleven Thousand Eight Hundred Only",
        )
        result = reconcile(multiline_po(), partial_grn(), invoice)
        self.assertEqual(result["status"], "MATCH")
        self.assertIn("LINE_NOT_INVOICED", codes(result))
        info = [i for i in result["issues"] if i["code"] == "LINE_NOT_INVOICED"]
        self.assertEqual(info[0]["severity"], "info")

    def test_previously_invoiced_reduces_available_qty(self):
        invoice = multiline_invoice()
        invoice["items"][1]["previously_invoiced"] = 5
        result = reconcile(multiline_po(), partial_grn(), invoice)
        self.assertIn("QTY_EXCEEDS_GRN", codes(result))


class GstSplitTest(unittest.TestCase):
    def test_inter_state_uses_igst(self):
        invoice = multiline_invoice(
            place_of_supply="29", cgst=None, sgst=None, igst=3600,
        )
        invoice = {k: v for k, v in invoice.items() if v is not None}
        result = reconcile(multiline_po(), partial_grn(), invoice)
        self.assertEqual(result["status"], "MATCH")
        self.assertEqual(result["computed"]["tax_type"], "INTER_STATE")
        self.assertEqual(result["computed"]["igst"], 3600.0)
        self.assertEqual(result["computed"]["cgst"], 0.0)

    def test_wrong_tax_head_flagged(self):
        # Place of supply is Karnataka (29) but CGST/SGST were charged.
        invoice = multiline_invoice(place_of_supply="29")
        result = reconcile(multiline_po(), partial_grn(), invoice)
        self.assertIn("TAX_HEAD_MISMATCH", codes(result))
        self.assertEqual(result["status"], "EXCEPTION")

    def test_supplier_state_from_gstin_prefix(self):
        invoice = multiline_invoice()
        del invoice["vendor_state"]
        po = multiline_po()
        del po["vendor_state"]
        result = reconcile(po, partial_grn(), invoice)
        self.assertEqual(result["computed"]["supplier_state"], "27")
        self.assertEqual(result["computed"]["tax_type"], "INTRA_STATE")


class GstinValidationTest(unittest.TestCase):
    def test_valid_gstin(self):
        self.assertEqual(validate_gstin("27AAPFU0939F1ZV"), [])
        self.assertEqual(validate_gstin("06ABCDE1234F1Z4"), [])

    def test_bad_checksum(self):
        problems = validate_gstin("27AAPFU0939F1Z5")
        self.assertEqual(problems[0][0], "GSTIN_CHECKSUM_MISMATCH")

    def test_bad_format(self):
        problems = validate_gstin("27AAPFU0939")
        self.assertEqual(problems[0][0], "GSTIN_INVALID")

    def test_invalid_invoice_gstin_flagged_in_reconcile(self):
        invoice = multiline_invoice(gstin="27AAPFU0939F1Z5")
        po = multiline_po()
        del po["vendor_gstin"]
        result = reconcile(po, partial_grn(), invoice)
        self.assertIn("GSTIN_CHECKSUM_MISMATCH", codes(result))

    def test_gstin_mismatch_between_po_and_invoice(self):
        invoice = multiline_invoice(gstin="06ABCDE1234F1Z4", vendor_state="06")
        result = reconcile(multiline_po(), partial_grn(), invoice)
        self.assertIn("GSTIN_MISMATCH", codes(result))


class ToleranceAndRoundOffTest(unittest.TestCase):
    def single(self, invoice_overrides=None, po_overrides=None, grn_qty=100):
        po = {"po_no": "PO-1", "vendor": "Acme", "qty": 100, "rate": 500,
              "hsn": "8471", "gst_rate": 18}
        po.update(po_overrides or {})
        invoice = {"po_no": "PO-1", "invoice_no": "INV-1", "vendor": "Acme",
                   "qty": 100, "rate": 500, "hsn": "8471", "gst_rate": 18,
                   "total": 59000}
        invoice.update(invoice_overrides or {})
        grn = {"po_no": "PO-1", "qty": grn_qty}
        return po, grn, invoice

    def test_rate_within_tolerance_passes(self):
        po, grn, invoice = self.single({"rate": 502, "total": 59236})
        strict = reconcile(po, grn, invoice)
        self.assertIn("RATE_OVERCHARGE", codes(strict))
        relaxed = reconcile(po, grn, invoice, tolerances={"rate": 5})
        self.assertEqual(relaxed["status"], "MATCH")
        percent = reconcile(po, grn, invoice, tolerances={"rate_percent": 1})
        self.assertEqual(percent["status"], "MATCH")

    def test_qty_tolerance(self):
        po, grn, invoice = self.single(grn_qty=99)
        self.assertIn("QTY_EXCEEDS_GRN", codes(reconcile(po, grn, invoice)))
        relaxed = reconcile(po, grn, invoice, tolerances={"qty": 1})
        self.assertEqual(relaxed["status"], "MATCH")

    def test_total_tolerance(self):
        po, grn, invoice = self.single({"total": 59000.50})
        self.assertIn("TOTAL_MISMATCH", codes(reconcile(po, grn, invoice)))
        relaxed = reconcile(po, grn, invoice, tolerances={"total": 1})
        self.assertEqual(relaxed["status"], "MATCH")

    def test_round_off_to_nearest_rupee(self):
        # 1 x 100.34 + 18% GST = 118.4012; vendor bills 118.
        po, grn, invoice = self.single(
            {"qty": 1, "rate": 100.34, "total": 118},
            {"qty": 1, "rate": 100.34},
            grn_qty=1,
        )
        result = reconcile(po, grn, invoice)
        self.assertEqual(result["status"], "MATCH")
        self.assertIn("ROUND_OFF_APPLIED", codes(result))
        self.assertAlmostEqual(result["computed"]["round_off"], -0.40, places=2)
        self.assertEqual(result["computed"]["total"], 118.0)

    def test_declared_round_off_field(self):
        po, grn, invoice = self.single(
            {"qty": 1, "rate": 100.34, "total": 118, "round_off": -0.40},
            {"qty": 1, "rate": 100.34},
            grn_qty=1,
        )
        result = reconcile(po, grn, invoice)
        self.assertEqual(result["status"], "MATCH")
        self.assertNotIn("TOTAL_MISMATCH", codes(result))


class HeaderCheckTest(unittest.TestCase):
    def test_vendor_mismatch(self):
        invoice = multiline_invoice(vendor="Globex")
        result = reconcile(multiline_po(), partial_grn(), invoice)
        self.assertIn("VENDOR_MISMATCH", codes(result))

    def test_vendor_legal_suffix_ignored(self):
        invoice = multiline_invoice(vendor="ACME TRADERS PVT. LTD.")
        result = reconcile(multiline_po(), partial_grn(), invoice)
        self.assertNotIn("VENDOR_MISMATCH", codes(result))

    def test_invoice_before_po(self):
        invoice = multiline_invoice(invoice_date="2026-01-01")
        result = reconcile(multiline_po(), partial_grn(), invoice)
        self.assertIn("INVOICE_BEFORE_PO", codes(result))

    def test_indian_date_format_accepted(self):
        invoice = multiline_invoice(invoice_date="12/01/2026")
        result = reconcile(multiline_po(), partial_grn(), invoice)
        self.assertNotIn("INVOICE_BEFORE_PO", codes(result))
        self.assertEqual(result["status"], "MATCH")

    def test_duplicate_seen_as_string(self):
        result = reconcile(
            multiline_po(), partial_grn(), multiline_invoice(),
            seen_invoices={"Acme Traders:INV-202"},
        )
        self.assertIn("DUPLICATE_INVOICE", codes(result))

    def test_amount_in_words_mismatch(self):
        invoice = multiline_invoice(
            amount_in_words="Rupees Twenty Three Thousand Seven Hundred Only"
        )
        result = reconcile(multiline_po(), partial_grn(), invoice)
        self.assertIn("AMOUNT_WORDS_MISMATCH", codes(result))

    def test_parse_amount_in_words_indian_system(self):
        self.assertEqual(
            parse_amount_in_words("Rupees One Lakh Fifty Thousand Only"),
            150000,
        )
        self.assertEqual(
            parse_amount_in_words("Two Crore Three Lakh and Fifty Paise"),
            20300000.50,
        )
        self.assertIsNone(parse_amount_in_words("not a number"))


class TextAndReportTest(unittest.TestCase):
    def test_parse_text_multiline_items(self):
        text = (
            "po_no: PO-202\n"
            "invoice_no: INV-202\n"
            "vendor: Acme Traders\n"
            "item: sku=KB-1 | description=Keyboard | qty=10 | rate=1000 "
            "| hsn=8471 | gst_rate=18\n"
            "item: sku=MS-2 | description=Mouse | qty=20 | rate=500 "
            "| hsn=8471 | gst_rate=18\n"
            "total: 23600\n"
        )
        parsed = parse_text(text)
        self.assertEqual(parsed["vendor"], "Acme Traders")
        self.assertEqual(len(parsed["items"]), 2)
        self.assertEqual(parsed["items"][0]["qty"], 10.0)
        result = reconcile(multiline_po(), partial_grn(), text)
        self.assertEqual(result["status"], "MATCH")

    def test_render_text_report(self):
        result = reconcile(multiline_po(), partial_grn(), multiline_invoice())
        report = render_text(result)
        self.assertIn("Status        : MATCH", report)
        self.assertIn("CGST", report)
        self.assertIn("23,600.00", report)

    def test_cli_text_format(self):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            exit_code = cli_main([
                os.path.join(ROOT, "samples", "po.json"),
                os.path.join(ROOT, "samples", "grn.json"),
                os.path.join(ROOT, "samples", "invoice.txt"),
                "--format", "text",
            ])
        self.assertEqual(exit_code, 0)
        self.assertIn("MATCH", buffer.getvalue())
        self.assertIn("53,100.00", buffer.getvalue())

    def test_issues_carry_severity(self):
        invoice = multiline_invoice(vendor="Globex")
        result = reconcile(multiline_po(), partial_grn(), invoice)
        for issue in result["issues"]:
            self.assertIn(issue["severity"], ("error", "warning", "info"))


if __name__ == "__main__":
    unittest.main()
