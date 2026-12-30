"""GST 3-way match engine: purchase order vs GRN vs vendor invoice.

Public API:
    reconcile(po, grn, inv, seen_invoices=None, tolerances=None)
    parse_text(text), load_doc(source)
    ToleranceConfig, validate_gstin, render_text, render_json
"""

from .engine import reconcile
from .ml import duplicate_similarity, score_invoice
from .models import Issue, LineItem, ToleranceConfig
from .parser import load_doc, normalise_document, parse_text
from .report import format_inr, render_json, render_text
from .validate import (
    gstin_checksum_char,
    normalise_state,
    normalise_vendor,
    parse_amount_in_words,
    parse_date,
    validate_gstin,
)

__all__ = [
    "Issue",
    "LineItem",
    "ToleranceConfig",
    "format_inr",
    "gstin_checksum_char",
    "load_doc",
    "normalise_document",
    "normalise_state",
    "normalise_vendor",
    "parse_amount_in_words",
    "parse_date",
    "parse_text",
    "duplicate_similarity",
    "reconcile",
    "score_invoice",
    "render_json",
    "render_text",
    "validate_gstin",
]

__version__ = "1.0.0"
