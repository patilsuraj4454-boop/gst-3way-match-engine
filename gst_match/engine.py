"""The 3-way match engine: PO vs GRN vs vendor invoice.

``reconcile`` is the public entry point.  It accepts each document as a
dict, a file path (JSON or plain text), or raw text, and returns a plain
dict::

    {
        "status": "MATCH" | "EXCEPTION",
        "computed": {"taxable": ..., "gst": ..., "cgst": ..., "sgst": ...,
                     "igst": ..., "tax_type": ..., "round_off": ...,
                     "total": ...},
        "issues": [{"code": ..., "detail": ..., "severity": ...}, ...],
        "lines": [... per-line computed detail ...],
        "documents": {... identifiers of the three documents ...},
    }

``status`` is ``EXCEPTION`` when any issue has severity ``error`` or
``warning``.  ``info`` issues are notes only (round-off applied, a PO
line not invoiced yet) and leave the status as ``MATCH``.

Checks performed, in order:

* header: PO number agreement, vendor agreement, GSTIN format/checksum
  and agreement, invoice/GRN dates against the PO date, duplicates;
* per line (matched by SKU, else HSN+description, else description,
  else HSN): invoiced qty vs cumulative GRN-received qty (net of
  previously invoiced qty), invoiced qty vs PO qty, rate vs PO rate,
  HSN and GST rate vs PO, declared line total;
* totals: taxable value, GST amount, CGST/SGST vs IGST split from the
  supplier state vs place of supply, declared tax heads, invoice total
  (with tolerance and round-off handling), amount in words.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Iterable, Optional

from .models import (
    SEVERITY_ERROR,
    SEVERITY_INFO,
    SEVERITY_WARNING,
    STATUS_EXCEPTION,
    STATUS_MATCH,
    TAX_INTER_STATE,
    TAX_INTRA_STATE,
    TAX_UNKNOWN,
    Document,
    Issue,
    LineItem,
    ToleranceConfig,
    money,
)
from .parser import normalise_document
from .validate import (
    gstin_state_code,
    normalise_state,
    normalise_vendor,
    parse_amount_in_words,
    parse_date,
    validate_gstin,
)

ZERO = Decimal("0")


def _match_lines(invoice_items: list, other_items: list) -> tuple:
    """Pair each invoice line with a line from another document.

    Matching runs strongest-key-first across all lines (SKU, then
    HSN+description, then description, then HSN) so a weak key never
    steals a line that a strong key would have claimed.  As a final
    fallback, a single-line invoice pairs with a single-line document
    even when neither carries any identity fields (the classic
    header-only PO/GRN/invoice shape).

    Returns ``(pairs, unmatched_other)`` where ``pairs`` is a list of
    ``(invoice_item, other_item_or_None)`` in invoice order.
    """
    remaining = list(other_items)
    matched: dict = {}
    key_strengths = ("sku", "hsn_desc", "desc", "hsn")
    for strength in key_strengths:
        for index, invoice_item in enumerate(invoice_items):
            if index in matched:
                continue
            wanted = [k for k in invoice_item.match_keys() if k[0] == strength]
            if not wanted:
                continue
            for candidate in remaining:
                if wanted[0] in candidate.match_keys():
                    matched[index] = candidate
                    remaining.remove(candidate)
                    break
    if len(invoice_items) == 1 and len(other_items) == 1 and 0 not in matched:
        matched[0] = other_items[0]
        remaining = []
    pairs = [(item, matched.get(i)) for i, item in enumerate(invoice_items)]
    return pairs, remaining


def _normalise_seen(seen_invoices: Optional[Iterable]) -> set:
    """Normalise the already-paid invoice set for duplicate detection.

    Entries may be ``(vendor, invoice_no)`` tuples, ``"Vendor:INV-9"``
    strings, or bare invoice numbers.  Vendor comparison ignores case
    and legal suffixes; a bare invoice number matches any vendor.
    """
    seen = set()
    for entry in seen_invoices or []:
        if isinstance(entry, (tuple, list)) and len(entry) == 2:
            vendor, invoice_no = entry
            seen.add((normalise_vendor(vendor), str(invoice_no).strip().upper()))
        elif isinstance(entry, str) and ":" in entry:
            vendor, invoice_no = entry.split(":", 1)
            seen.add((normalise_vendor(vendor), invoice_no.strip().upper()))
        elif entry is not None:
            seen.add(("", str(entry).strip().upper()))
    return seen


def _check_headers(po: Document, grn: Document, invoice: Document, seen: set) -> list:
    """Header-level checks: numbers, vendor, GSTINs, dates, duplicates."""
    issues = []

    if po.po_no is not None and str(invoice.po_no) != str(po.po_no):
        issues.append(Issue(
            "PO_MISMATCH",
            "invoice po %s != %s" % (invoice.po_no, po.po_no),
        ))
    if po.po_no is not None and grn.po_no is not None and str(grn.po_no) != str(po.po_no):
        issues.append(Issue("GRN_PO_MISMATCH", "GRN PO differs from PO"))

    if po.vendor and invoice.vendor:
        if normalise_vendor(po.vendor) != normalise_vendor(invoice.vendor):
            issues.append(Issue(
                "VENDOR_MISMATCH",
                "invoice vendor %r != PO vendor %r" % (invoice.vendor, po.vendor),
            ))
    if po.vendor and grn.vendor:
        if normalise_vendor(po.vendor) != normalise_vendor(grn.vendor):
            issues.append(Issue(
                "VENDOR_MISMATCH",
                "GRN vendor %r != PO vendor %r" % (grn.vendor, po.vendor),
                SEVERITY_WARNING,
            ))

    for label, doc in (("invoice", invoice), ("PO", po)):
        if doc.gstin:
            for code, detail in validate_gstin(doc.gstin):
                issues.append(Issue(code, "%s %s" % (label, detail)))
            declared_state = normalise_state(doc.supplier_state)
            embedded_state = gstin_state_code(doc.gstin)
            if declared_state and embedded_state and declared_state != embedded_state:
                issues.append(Issue(
                    "GSTIN_STATE_MISMATCH",
                    "%s GSTIN state %s != declared supplier state %s"
                    % (label, embedded_state, declared_state),
                    SEVERITY_WARNING,
                ))
    if po.gstin and invoice.gstin:
        if str(po.gstin).strip().upper() != str(invoice.gstin).strip().upper():
            issues.append(Issue(
                "GSTIN_MISMATCH",
                "invoice GSTIN %s != PO GSTIN %s" % (invoice.gstin, po.gstin),
            ))

    po_date = parse_date(po.date)
    invoice_date = parse_date(invoice.date)
    grn_date = parse_date(grn.date)
    if po.date and po_date is None:
        issues.append(Issue(
            "DATE_UNPARSEABLE", "PO date %r not recognised" % po.date, SEVERITY_INFO
        ))
    if invoice.date and invoice_date is None:
        issues.append(Issue(
            "DATE_UNPARSEABLE",
            "invoice date %r not recognised" % invoice.date,
            SEVERITY_INFO,
        ))
    if po_date and invoice_date and invoice_date < po_date:
        issues.append(Issue(
            "INVOICE_BEFORE_PO",
            "invoice date %s is before PO date %s" % (invoice_date, po_date),
        ))
    if po_date and grn_date and grn_date < po_date:
        issues.append(Issue(
            "GRN_BEFORE_PO",
            "GRN date %s is before PO date %s" % (grn_date, po_date),
            SEVERITY_WARNING,
        ))
    if invoice_date and grn_date and invoice_date < grn_date:
        issues.append(Issue(
            "INVOICE_BEFORE_GRN",
            "invoice date %s is before GRN date %s" % (invoice_date, grn_date),
            SEVERITY_INFO,
        ))

    if invoice.invoice_no is not None:
        vendor_key = normalise_vendor(invoice.vendor)
        number_key = str(invoice.invoice_no).strip().upper()
        if (vendor_key, number_key) in seen or ("", number_key) in seen:
            issues.append(Issue(
                "DUPLICATE_INVOICE",
                "invoice %s from %s already seen/paid"
                % (invoice.invoice_no, invoice.vendor),
            ))
    return issues


def _tax_treatment(po: Document, invoice: Document) -> tuple:
    """Decide intra-state (CGST+SGST) vs inter-state (IGST).

    Supplier state comes from the invoice (declared state, else GSTIN
    prefix), falling back to the PO.  Place of supply comes from the
    invoice, falling back to the PO's buyer state.  When either side is
    unknown the treatment is ``UNKNOWN`` and no split is asserted --
    missing data is not treated as an exception.
    """
    supplier_state = (
        normalise_state(invoice.supplier_state)
        or gstin_state_code(invoice.gstin)
        or normalise_state(po.supplier_state)
        or gstin_state_code(po.gstin)
    )
    place_of_supply = normalise_state(invoice.place_of_supply) or normalise_state(
        po.place_of_supply
    )
    if supplier_state and place_of_supply:
        if supplier_state == place_of_supply:
            return TAX_INTRA_STATE, supplier_state, place_of_supply
        return TAX_INTER_STATE, supplier_state, place_of_supply
    return TAX_UNKNOWN, supplier_state, place_of_supply


def _check_lines(po: Document, grn: Document, invoice: Document,
                 tolerances: ToleranceConfig) -> tuple:
    """Per-line checks plus computed taxable/GST and line detail rows."""
    issues = []
    po_pairs, unmatched_po = _match_lines(invoice.items, po.items)
    grn_pairs, _unmatched_grn = _match_lines(invoice.items, grn.items)
    grn_by_invoice = {id(inv): other for inv, other in grn_pairs}

    total_taxable = ZERO
    total_gst = ZERO
    line_rows = []

    for invoice_item, po_item in po_pairs:
        label = invoice_item.label
        qty = invoice_item.qty or ZERO
        rate = invoice_item.rate or ZERO
        gst_rate = invoice_item.gst_rate or ZERO
        taxable = qty * rate
        gst = taxable * gst_rate / Decimal("100")
        total_taxable += taxable
        total_gst += gst

        grn_item = grn_by_invoice.get(id(invoice_item))
        received = (grn_item.qty_received if grn_item else None) or ZERO
        available = received - (invoice_item.previously_invoiced or ZERO)
        if qty > available + tolerances.qty:
            detail = "invoiced %s > received %s" % (_fmt_qty(qty), _fmt_qty(received))
            if invoice_item.previously_invoiced:
                detail += " (less %s previously invoiced)" % _fmt_qty(
                    invoice_item.previously_invoiced
                )
            issues.append(Issue("QTY_EXCEEDS_GRN", detail, line=label))

        if po_item is None:
            issues.append(Issue(
                "LINE_NOT_ON_PO",
                "invoice line %s has no matching PO line" % label,
                line=label,
            ))
        else:
            ordered = po_item.qty or ZERO
            if qty > ordered + tolerances.qty:
                issues.append(Issue(
                    "QTY_EXCEEDS_PO",
                    "invoiced %s > ordered %s" % (_fmt_qty(qty), _fmt_qty(ordered)),
                    line=label,
                ))
            po_rate = po_item.rate or ZERO
            allowance = tolerances.rate_allowance(po_rate)
            if rate > po_rate + allowance:
                issues.append(Issue(
                    "RATE_OVERCHARGE",
                    "invoice rate %s vs PO rate %s" % (_fmt_qty(rate), _fmt_qty(po_rate)),
                    line=label,
                ))
            elif rate < po_rate - allowance:
                issues.append(Issue(
                    "RATE_UNDERCHARGE",
                    "invoice rate %s below PO rate %s" % (_fmt_qty(rate), _fmt_qty(po_rate)),
                    SEVERITY_WARNING,
                    line=label,
                ))
            if po_item.hsn and invoice_item.hsn:
                if str(invoice_item.hsn) != str(po_item.hsn):
                    issues.append(Issue(
                        "HSN_MISMATCH",
                        "invoice HSN %s vs PO %s" % (invoice_item.hsn, po_item.hsn),
                        line=label,
                    ))
            elif po_item.hsn and not invoice_item.hsn:
                issues.append(Issue(
                    "HSN_MISSING",
                    "invoice line has no HSN; PO HSN is %s" % po_item.hsn,
                    SEVERITY_WARNING,
                    line=label,
                ))
            po_gst_rate = po_item.gst_rate or ZERO
            if gst_rate != po_gst_rate:
                issues.append(Issue(
                    "GST_RATE_MISMATCH",
                    "invoice GST %s%% vs PO %s%%"
                    % (_fmt_qty(gst_rate), _fmt_qty(po_gst_rate)),
                    line=label,
                ))

        if invoice_item.declared_total is not None:
            expected_line = taxable + gst
            difference = abs(invoice_item.declared_total - expected_line)
            rounded_ok = (
                difference <= tolerances.round_off
                and invoice_item.declared_total == invoice_item.declared_total.to_integral_value()
            )
            if difference > tolerances.total and not rounded_ok:
                issues.append(Issue(
                    "LINE_TOTAL_MISMATCH",
                    "line total %s vs computed %s"
                    % (money(invoice_item.declared_total), money(expected_line)),
                    line=label,
                ))

        line_rows.append({
            "line": label,
            "sku": invoice_item.sku,
            "description": invoice_item.description,
            "hsn": invoice_item.hsn,
            "qty_invoiced": _qty_number(qty),
            "qty_received": _qty_number(received),
            "qty_ordered": _qty_number(po_item.qty) if po_item else None,
            "rate_invoice": money(rate),
            "rate_po": money(po_item.rate) if po_item and po_item.rate is not None else None,
            "gst_rate": _qty_number(gst_rate),
            "taxable": money(taxable),
            "gst": money(gst),
            "total": money(taxable + gst),
        })

    for po_item in unmatched_po:
        # A PO line that is not on this invoice is normal for partial
        # invoicing, so it is a note, not an exception.
        if po.items and invoice.items:
            issues.append(Issue(
                "LINE_NOT_INVOICED",
                "PO line %s not on this invoice" % po_item.label,
                SEVERITY_INFO,
                line=po_item.label,
            ))
    return issues, total_taxable, total_gst, line_rows


def _fmt_qty(value: Decimal) -> str:
    """Format a Decimal without trailing zeros (100, 2.5, 0.01)."""
    text = format(value.normalize(), "f") if value else "0"
    return text


def _qty_number(value: Optional[Decimal]) -> Optional[float]:
    """Quantity as int when whole, else float; ``None`` stays ``None``."""
    if value is None:
        return None
    if value == value.to_integral_value():
        return int(value)
    return float(value)


def _check_totals(invoice: Document, taxable: Decimal, gst: Decimal,
                  tax_type: str, tolerances: ToleranceConfig) -> tuple:
    """Declared-vs-computed checks on taxable, tax heads, total, words.

    Returns ``(issues, cgst, sgst, igst, round_off, computed_total)``.
    """
    issues = []

    if tax_type == TAX_INTRA_STATE:
        cgst = (gst / 2).quantize(Decimal("0.01"))
        sgst = gst - cgst
        igst = ZERO
    elif tax_type == TAX_INTER_STATE:
        cgst = sgst = ZERO
        igst = gst
    else:
        cgst = sgst = igst = ZERO

    if invoice.declared_taxable is not None:
        if abs(invoice.declared_taxable - taxable) > tolerances.total:
            issues.append(Issue(
                "TAXABLE_MISMATCH",
                "invoice taxable %s vs computed %s"
                % (money(invoice.declared_taxable), money(taxable)),
            ))
    if invoice.declared_gst is not None:
        if abs(invoice.declared_gst - gst) > tolerances.total:
            issues.append(Issue(
                "GST_AMOUNT_MISMATCH",
                "invoice GST amount %s vs computed %s"
                % (money(invoice.declared_gst), money(gst)),
            ))

    declared_heads = {
        "CGST": invoice.declared_cgst,
        "SGST": invoice.declared_sgst,
        "IGST": invoice.declared_igst,
    }
    if any(value is not None for value in declared_heads.values()):
        if tax_type == TAX_INTRA_STATE and (invoice.declared_igst or ZERO) > 0:
            issues.append(Issue(
                "TAX_HEAD_MISMATCH",
                "intra-state supply charged IGST instead of CGST+SGST",
            ))
        if tax_type == TAX_INTER_STATE and (
            (invoice.declared_cgst or ZERO) > 0 or (invoice.declared_sgst or ZERO) > 0
        ):
            issues.append(Issue(
                "TAX_HEAD_MISMATCH",
                "inter-state supply charged CGST/SGST instead of IGST",
            ))
        expected_heads = {"CGST": cgst, "SGST": sgst, "IGST": igst}
        for head, declared in declared_heads.items():
            if declared is None or tax_type == TAX_UNKNOWN:
                continue
            if abs(declared - expected_heads[head]) > tolerances.total:
                issues.append(Issue(
                    "TAX_HEAD_MISMATCH",
                    "invoice %s %s vs computed %s"
                    % (head, money(declared), money(expected_heads[head])),
                ))

    declared_round_off = invoice.declared_round_off or ZERO
    expected_total = taxable + gst + declared_round_off
    round_off = declared_round_off
    computed_total = expected_total

    if invoice.total is None:
        issues.append(Issue(
            "TOTAL_MISMATCH",
            "invoice total missing; computed %s" % money(expected_total),
        ))
    else:
        difference = invoice.total - expected_total
        if abs(difference) <= tolerances.total:
            pass
        elif (
            abs(difference) <= tolerances.round_off
            and invoice.total == invoice.total.to_integral_value()
            and not declared_round_off
        ):
            # Vendor rounded the payable to the nearest rupee; accept
            # and record the round-off instead of raising an exception.
            round_off = difference
            computed_total = invoice.total
            issues.append(Issue(
                "ROUND_OFF_APPLIED",
                "invoice total rounded to nearest rupee (round-off %s)"
                % money(difference),
                SEVERITY_INFO,
            ))
        else:
            issues.append(Issue(
                "TOTAL_MISMATCH",
                "invoice total %s vs computed %s"
                % (money(invoice.total), money(expected_total)),
            ))

    if invoice.amount_in_words:
        words_amount = parse_amount_in_words(invoice.amount_in_words)
        reference = invoice.total if invoice.total is not None else computed_total
        if words_amount is None:
            issues.append(Issue(
                "AMOUNT_WORDS_UNPARSEABLE",
                "amount in words %r could not be parsed" % invoice.amount_in_words,
                SEVERITY_INFO,
            ))
        elif abs(words_amount - reference) > max(tolerances.total, tolerances.round_off):
            issues.append(Issue(
                "AMOUNT_WORDS_MISMATCH",
                "amount in words %s != invoice total %s"
                % (money(words_amount), money(reference)),
                SEVERITY_WARNING,
            ))

    return issues, cgst, sgst, igst, round_off, computed_total


def reconcile(po: Any, grn: Any, inv: Any, seen_invoices: Optional[Iterable] = None,
              tolerances: Any = None) -> dict:
    """Run the 3-way match and return the result dict described above.

    Args:
        po: Purchase order -- dict, JSON/text file path, or raw text.
        grn: Goods receipt note -- same shapes, plus a list of receipts
            or a dict with a ``receipts`` list for partial deliveries
            (received quantities are summed across receipts).
        inv: Vendor invoice -- dict, file path, or raw text.
        seen_invoices: Already-paid invoices for duplicate detection;
            ``(vendor, invoice_no)`` tuples or ``"Vendor:INV-9"`` strings.
        tolerances: ``None``, a dict, or a
            :class:`gst_match.models.ToleranceConfig`.
    """
    config = ToleranceConfig.coerce(tolerances)
    po_doc = normalise_document(po, "po")
    grn_doc = normalise_document(grn, "grn")
    invoice_doc = normalise_document(inv, "invoice")

    issues = _check_headers(po_doc, grn_doc, invoice_doc, _normalise_seen(seen_invoices))
    line_issues, taxable, gst, line_rows = _check_lines(
        po_doc, grn_doc, invoice_doc, config
    )
    issues.extend(line_issues)

    tax_type, supplier_state, place_of_supply = _tax_treatment(po_doc, invoice_doc)
    total_issues, cgst, sgst, igst, round_off, computed_total = _check_totals(
        invoice_doc, taxable, gst, tax_type, config
    )
    issues.extend(total_issues)

    has_exception = any(
        issue.severity in (SEVERITY_ERROR, SEVERITY_WARNING) for issue in issues
    )
    return {
        "status": STATUS_EXCEPTION if has_exception else STATUS_MATCH,
        "computed": {
            "taxable": money(taxable),
            "gst": money(gst),
            "cgst": money(cgst),
            "sgst": money(sgst),
            "igst": money(igst),
            "tax_type": tax_type,
            "supplier_state": supplier_state,
            "place_of_supply": place_of_supply,
            "round_off": money(round_off),
            "total": money(computed_total),
        },
        "issues": [issue.to_dict() for issue in issues],
        "lines": line_rows,
        "documents": {
            "po_no": po_doc.po_no,
            "grn_nos": grn_doc.grn_nos,
            "invoice_no": invoice_doc.invoice_no,
            "vendor": invoice_doc.vendor or po_doc.vendor,
        },
    }
