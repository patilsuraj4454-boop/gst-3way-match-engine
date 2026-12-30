"""Human-readable and JSON rendering of a reconciliation result."""

from __future__ import annotations

import json
from decimal import Decimal

from .models import SEVERITY_ERROR, SEVERITY_INFO, SEVERITY_WARNING


def format_inr(value) -> str:
    """Format an amount with Indian digit grouping, e.g. ``1,23,456.78``."""
    amount = Decimal(str(value)).quantize(Decimal("0.01"))
    sign = "-" if amount < 0 else ""
    amount = abs(amount)
    rupees = int(amount)
    paise = int((amount - rupees) * 100)
    digits = str(rupees)
    if len(digits) <= 3:
        grouped = digits
    else:
        head, tail = digits[:-3], digits[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        grouped = ",".join(parts + [tail])
    return "%s%s.%02d" % (sign, grouped, paise)


def render_json(result: dict) -> str:
    """Render the result dict as indented JSON (the CLI default)."""
    return json.dumps(result, indent=2)


def _line_table(lines: list) -> list:
    """Build fixed-width table rows for the per-line detail."""
    header = "%-18s %8s %8s %8s %12s %12s %12s" % (
        "Line", "Inv qty", "Rec qty", "PO qty", "Rate", "Taxable", "GST",
    )
    rows = [header, "-" * len(header)]
    for line in lines:
        rows.append(
            "%-18s %8s %8s %8s %12s %12s %12s"
            % (
                str(line["line"])[:18],
                line["qty_invoiced"],
                line["qty_received"],
                line["qty_ordered"] if line["qty_ordered"] is not None else "-",
                format_inr(line["rate_invoice"]),
                format_inr(line["taxable"]),
                format_inr(line["gst"]),
            )
        )
    return rows


def render_text(result: dict) -> str:
    """Render a plain-text summary suitable for email or terminal output."""
    computed = result["computed"]
    documents = result.get("documents", {})
    out = []
    out.append("3-WAY MATCH REPORT")
    out.append("==================")
    out.append("Status        : %s" % result["status"])
    out.append("PO            : %s" % (documents.get("po_no") or "-"))
    grn_nos = documents.get("grn_nos") or []
    out.append("GRN           : %s" % (", ".join(str(g) for g in grn_nos) or "-"))
    out.append("Invoice       : %s" % (documents.get("invoice_no") or "-"))
    out.append("Vendor        : %s" % (documents.get("vendor") or "-"))
    out.append("")

    if result.get("lines"):
        out.extend(_line_table(result["lines"]))
        out.append("")

    out.append("Taxable value : %s" % format_inr(computed["taxable"]))
    tax_type = computed.get("tax_type", "UNKNOWN")
    if tax_type == "INTRA_STATE":
        out.append(
            "CGST          : %s" % format_inr(computed["cgst"])
        )
        out.append(
            "SGST          : %s" % format_inr(computed["sgst"])
        )
    elif tax_type == "INTER_STATE":
        out.append("IGST          : %s" % format_inr(computed["igst"]))
    else:
        out.append("GST           : %s (split unknown: state data missing)"
                   % format_inr(computed["gst"]))
    if computed.get("round_off"):
        out.append("Round-off     : %s" % format_inr(computed["round_off"]))
    out.append("Computed total: %s" % format_inr(computed["total"]))
    out.append("")

    issues = result.get("issues", [])
    if not issues:
        out.append("Issues: none -- invoice is clear for payment.")
    else:
        out.append("Issues (%d):" % len(issues))
        for severity in (SEVERITY_ERROR, SEVERITY_WARNING, SEVERITY_INFO):
            for issue in issues:
                if issue.get("severity", SEVERITY_ERROR) != severity:
                    continue
                line_suffix = " [%s]" % issue["line"] if issue.get("line") else ""
                out.append(
                    "  %-7s %s%s -- %s"
                    % (severity.upper(), issue["code"], line_suffix, issue["detail"])
                )
    return "\n".join(out)
