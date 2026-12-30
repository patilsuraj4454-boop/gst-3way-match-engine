"""Input parsing: JSON files, plain-text documents, and normalisation.

Three input shapes are supported for every document (PO, GRN, invoice):

* a ``dict`` passed directly to :func:`gst_match.engine.reconcile`,
* a path to a JSON file, or a JSON string,
* a path to a plain-text file of ``key: value`` lines, optionally with
  one ``item:`` line per line item for multi-line documents.

Single-line documents put ``qty`` / ``rate`` / ``hsn`` / ``gst_rate`` at
the top level; multi-line documents use an ``items`` list instead.  Both
are normalised into :class:`gst_match.models.Document` here so the engine
only ever deals with line items.
"""

from __future__ import annotations

import json
import os
import re
from decimal import Decimal
from typing import Any, Optional

from .models import Document, LineItem, dec

# Fields copied verbatim (as strings) from plain-text documents.
TEXT_STRING_FIELDS = {
    "po_no", "invoice_no", "grn_no", "vendor", "supplier", "gstin",
    "vendor_gstin", "supplier_gstin", "hsn", "sku", "description",
    "place_of_supply", "vendor_state", "supplier_state", "buyer_state",
    "state", "invoice_date", "po_date", "grn_date", "date",
    "amount_in_words",
}

# Fields converted to float in plain-text documents (the historical
# ``parse_text`` behaviour: ``parse_text("qty: 5")["qty"] == 5.0``).
TEXT_NUMBER_FIELDS = {
    "qty", "quantity", "qty_received", "rate", "gst_rate", "total",
    "taxable", "taxable_value", "cgst", "sgst", "igst", "gst_amount",
    "round_off", "previously_invoiced", "previously_invoiced_qty",
}

_ITEM_SPLIT_RE = re.compile(r"[|;]")
_KEY_VALUE_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*[:=]\s*(.*)$")


def _coerce_text_value(key: str, value: str) -> Any:
    """Convert a raw text value to float for known numeric fields."""
    value = value.strip().strip(",")
    if key in TEXT_NUMBER_FIELDS:
        number = dec(value)
        if number is None:
            leading = re.match(r"-?[0-9][0-9,]*(\.[0-9]+)?", value)
            number = dec(leading.group(0)) if leading else None
        return float(number) if number is not None else value
    return value


def _parse_item_line(value: str) -> dict:
    """Parse one ``item:`` line into a line-item dict.

    Fields are ``key=value`` pairs separated by ``|`` or ``;`` (commas
    also work when every field uses ``=``), for example::

        item: sku=KB-1 | description=Keyboard | qty=10 | rate=1000 | hsn=8471 | gst_rate=18
    """
    segments = [s.strip() for s in _ITEM_SPLIT_RE.split(value) if s.strip()]
    if len(segments) == 1 and "," in value:
        segments = [s.strip() for s in value.split(",") if s.strip()]
    item = {}
    for segment in segments:
        match = _KEY_VALUE_RE.match(segment)
        if match:
            key = match.group(1).lower()
            item[key] = _coerce_text_value(key, match.group(2))
    return item


def parse_text(text: str) -> dict:
    """Parse a plain-text document of ``key: value`` lines into a dict.

    String fields are kept as text (so multi-word vendor names and
    amount-in-words survive), known numeric fields become floats, and
    each ``item:`` line becomes one entry in the ``items`` list.
    Unknown keys are preserved as strings.
    """
    out: dict = {}
    items = []
    for raw_line in str(text).splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        match = _KEY_VALUE_RE.match(line)
        if not match:
            continue
        key = match.group(1).lower()
        value = match.group(2).strip()
        if key in ("item", "line", "line_item"):
            item = _parse_item_line(value)
            if item:
                items.append(item)
        else:
            out[key] = _coerce_text_value(key, value)
    if items:
        out["items"] = items
    if not out:
        # Fallback for compact single-line text without newlines, e.g.
        # "qty: 5 rate: 100".  Scan for known fields anywhere in the text.
        for key in sorted(TEXT_STRING_FIELDS):
            found = re.search(rf"{key}\s*[:=]\s*([A-Za-z0-9\-/]+)", text, re.I)
            if found:
                out[key] = found.group(1)
        for key in sorted(TEXT_NUMBER_FIELDS):
            found = re.search(rf"{key}\s*[:=]\s*([0-9.]+)", text, re.I)
            if found:
                out[key] = float(found.group(1))
    return out


def load_doc(source: Any) -> Any:
    """Load a document from a dict, a list, a file path, or raw text.

    Dicts and lists pass through unchanged.  Strings that name an
    existing file are read from disk (JSON if it parses as JSON, plain
    text otherwise); other strings are treated as JSON if they look like
    it, else as plain-text document content.
    """
    if isinstance(source, (dict, list)):
        return source
    if isinstance(source, (str, os.PathLike)):
        text = str(source)
        if os.path.exists(text):
            with open(text, "r", encoding="utf-8") as handle:
                content = handle.read()
            try:
                return json.loads(content)
            except json.JSONDecodeError:
                return parse_text(content)
        stripped = text.strip()
        if stripped.startswith("{") or stripped.startswith("["):
            try:
                return json.loads(stripped)
            except json.JSONDecodeError:
                pass
        return parse_text(text)
    raise TypeError("document must be a dict, list, path, or text; got %r" % type(source))


def _first(raw: dict, *keys: str) -> Any:
    """Return the first present, non-empty value among ``keys``."""
    for key in keys:
        if key in raw and raw[key] not in (None, ""):
            return raw[key]
    return None


def _normalise_item(raw: dict, kind: str, header_gst_rate: Optional[Decimal]) -> LineItem:
    """Normalise one raw line-item dict, resolving field aliases."""
    qty = dec(_first(raw, "qty", "quantity", "qty_invoiced", "qty_ordered"))
    qty_received = dec(
        _first(raw, "qty_received", "received_qty", "qty_accepted", "accepted_qty")
    )
    if kind == "grn" and qty_received is None:
        # On a GRN the plain ``qty`` means "quantity received".
        qty_received = qty
    cumulative = dec(_first(raw, "cumulative_received", "qty_received_cumulative"))
    if cumulative is not None:
        qty_received = cumulative
    gst_rate = dec(_first(raw, "gst_rate", "tax_rate", "gst"))
    if gst_rate is None:
        gst_rate = header_gst_rate
    hsn = _first(raw, "hsn", "hsn_code", "sac", "sac_code")
    return LineItem(
        sku=_first(raw, "sku", "item_code", "code", "product_code"),
        description=_first(raw, "description", "desc", "name", "item_name", "item"),
        hsn=str(hsn) if hsn is not None else None,
        qty=qty,
        qty_received=qty_received,
        previously_invoiced=dec(
            _first(raw, "previously_invoiced", "previously_invoiced_qty"),
            Decimal("0"),
        ),
        rate=dec(_first(raw, "rate", "price", "unit_price")),
        gst_rate=gst_rate,
        declared_total=dec(_first(raw, "total", "line_total", "amount")),
        raw=dict(raw),
    )


def _aggregate_grn_receipts(receipts: list) -> Document:
    """Merge several GRN receipts into one cumulative-received document.

    Partial deliveries arrive as multiple GRNs against the same PO; the
    received quantity for a line is the sum across receipts.  Lines are
    merged by their strongest match key (SKU, else HSN+description, ...).
    """
    merged = Document(kind="grn")
    by_key: dict = {}
    for receipt in receipts:
        doc = normalise_document(receipt, "grn")
        if merged.po_no is None:
            merged.po_no = doc.po_no
        if merged.vendor is None:
            merged.vendor = doc.vendor
        if merged.date is None:
            merged.date = doc.date
        merged.grn_nos.extend(doc.grn_nos)
        for item in doc.items:
            keys = item.match_keys()
            key = keys[0] if keys else ("line", len(by_key))
            if key in by_key:
                existing = by_key[key]
                existing.qty_received = (existing.qty_received or Decimal("0")) + (
                    item.qty_received or Decimal("0")
                )
            else:
                by_key[key] = item
                merged.items.append(item)
    return merged


def normalise_document(source: Any, kind: str) -> Document:
    """Normalise any supported input shape into a :class:`Document`."""
    raw = load_doc(source)

    if isinstance(raw, list):
        if kind != "grn":
            raise ValueError("only the GRN may be a list of receipts")
        return _aggregate_grn_receipts(raw)
    if not isinstance(raw, dict):
        raise ValueError("%s document must be a JSON object or text document" % kind)

    if kind == "grn":
        receipts = _first(raw, "receipts", "grns", "deliveries")
        if isinstance(receipts, list) and receipts:
            merged = _aggregate_grn_receipts(receipts)
            if merged.po_no is None:
                merged.po_no = _first(raw, "po_no", "po_number")
            return merged

    header_gst_rate = dec(_first(raw, "gst_rate", "tax_rate"))
    raw_items = _first(raw, "items", "lines", "line_items")
    items = []
    if isinstance(raw_items, list):
        items = [
            _normalise_item(item, kind, header_gst_rate)
            for item in raw_items
            if isinstance(item, dict)
        ]
    if not items:
        # Single-line document: synthesise one line from header fields.
        header_item = {
            key: raw[key]
            for key in (
                "sku", "description", "hsn", "qty", "quantity", "qty_received",
                "rate", "gst_rate", "previously_invoiced",
                "previously_invoiced_qty",
            )
            if key in raw
        }
        if header_item:
            items = [_normalise_item(header_item, kind, header_gst_rate)]

    date_value = _first(
        raw,
        {"po": "po_date", "invoice": "invoice_date", "grn": "grn_date"}[kind],
        "date",
    )
    grn_no = _first(raw, "grn_no", "grn_number")
    return Document(
        kind=kind,
        raw=dict(raw),
        po_no=_first(raw, "po_no", "po_number"),
        invoice_no=_first(raw, "invoice_no", "invoice_number", "bill_no"),
        grn_nos=[grn_no] if grn_no else [],
        vendor=_first(raw, "vendor", "supplier", "seller", "vendor_name", "supplier_name"),
        gstin=_first(raw, "gstin", "vendor_gstin", "supplier_gstin", "seller_gstin"),
        supplier_state=_first(
            raw, "vendor_state", "supplier_state", "seller_state", "state"
        ),
        place_of_supply=_first(
            raw, "place_of_supply", "place_of_supply_state", "pos", "buyer_state"
        ),
        date=str(date_value) if date_value is not None else None,
        total=dec(_first(raw, "total", "invoice_total", "grand_total", "amount_payable")),
        declared_taxable=dec(_first(raw, "taxable", "taxable_value", "subtotal")),
        declared_gst=dec(_first(raw, "gst_amount", "tax_amount", "total_gst")),
        declared_cgst=dec(_first(raw, "cgst", "cgst_amount")),
        declared_sgst=dec(_first(raw, "sgst", "sgst_amount")),
        declared_igst=dec(_first(raw, "igst", "igst_amount")),
        declared_round_off=dec(_first(raw, "round_off", "rounding", "roundoff")),
        amount_in_words=_first(raw, "amount_in_words", "total_in_words", "words"),
        items=items,
    )
