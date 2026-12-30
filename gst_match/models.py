"""Core data models for the PO / GRN / invoice 3-way match engine.

The public API works with plain dictionaries (see :mod:`gst_match.engine`),
but internally every document is normalised into the dataclasses defined
here.  All monetary and quantity arithmetic uses :class:`decimal.Decimal`
so that paise-level rounding is deterministic and never depends on binary
floating point representation.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Mapping, Optional

# Severity levels attached to every issue.  ``error`` and ``warning``
# issues turn the overall status into ``EXCEPTION``; ``info`` issues are
# notes (for example an applied round-off, or a PO line that has simply
# not been invoiced yet) and do not block payment on their own.
SEVERITY_ERROR = "error"
SEVERITY_WARNING = "warning"
SEVERITY_INFO = "info"

STATUS_MATCH = "MATCH"
STATUS_EXCEPTION = "EXCEPTION"

# Tax treatment decided from the supplier state vs the place of supply.
TAX_INTRA_STATE = "INTRA_STATE"   # CGST + SGST
TAX_INTER_STATE = "INTER_STATE"   # IGST
TAX_UNKNOWN = "UNKNOWN"           # state data missing; split not decided

CENT = Decimal("0.01")


def dec(value: Any, default: Optional[Decimal] = None) -> Optional[Decimal]:
    """Convert ``value`` to :class:`Decimal` via ``str`` to avoid float noise.

    Returns ``default`` when the value is ``None``, empty, or not numeric.
    """
    if value is None or value == "":
        return default
    try:
        return Decimal(str(value).replace(",", "").strip())
    except (InvalidOperation, ValueError, AttributeError):
        return default


def money(value: Decimal) -> float:
    """Round a Decimal amount to paise (2 places, half-up) as a float."""
    return float(value.quantize(CENT, rounding=ROUND_HALF_UP))


@dataclass
class Issue:
    """A single reconciliation finding."""

    code: str
    detail: str
    severity: str = SEVERITY_ERROR
    line: Optional[str] = None

    def to_dict(self) -> dict:
        """Serialise to the plain-dict shape used in the result."""
        out = {"code": self.code, "detail": self.detail, "severity": self.severity}
        if self.line:
            out["line"] = self.line
        return out


@dataclass
class ToleranceConfig:
    """How much disagreement is tolerated before an issue is raised.

    Attributes:
        rate: Absolute per-unit rate difference allowed (rupees).
        rate_percent: Rate difference allowed as a percentage of the PO
            rate.  The effective allowance is the larger of ``rate`` and
            the percentage amount.
        qty: Quantity difference allowed (units), applied to both the
            GRN-received and PO-ordered comparisons.
        total: Absolute difference allowed on declared totals and tax
            amounts (rupees).  Defaults to one paisa, matching the
            original single-line behaviour.
        round_off: Largest difference that may be explained as the
            invoice total being rounded to the nearest rupee.  Only
            applied when the declared total is a whole number of rupees.
    """

    rate: Decimal = Decimal("0")
    rate_percent: Decimal = Decimal("0")
    qty: Decimal = Decimal("0")
    total: Decimal = CENT
    round_off: Decimal = Decimal("1.00")

    @classmethod
    def coerce(cls, value: Any) -> "ToleranceConfig":
        """Build a config from ``None``, a dict, or an existing config.

        Dict keys may be the field names (``rate``, ``qty``, ``total``,
        ``round_off``, ``rate_percent``) or the ``*_tolerance`` spellings
        used by the CLI flags.
        """
        if value is None:
            return cls()
        if isinstance(value, cls):
            return value
        if isinstance(value, Mapping):
            aliases = {
                "rate_tolerance": "rate",
                "rate_tolerance_pct": "rate_percent",
                "rate_percent_tolerance": "rate_percent",
                "qty_tolerance": "qty",
                "quantity_tolerance": "qty",
                "total_tolerance": "total",
                "round_off_limit": "round_off",
            }
            kwargs = {}
            for key, raw in value.items():
                field_name = aliases.get(key, key)
                if field_name in cls.__dataclass_fields__:
                    parsed = dec(raw)
                    if parsed is not None:
                        kwargs[field_name] = parsed
            return cls(**kwargs)
        raise TypeError("tolerances must be None, a dict, or ToleranceConfig")

    def rate_allowance(self, po_rate: Decimal) -> Decimal:
        """Effective per-unit rate allowance for a given PO rate."""
        percent_amount = po_rate * self.rate_percent / Decimal("100")
        return max(self.rate, percent_amount)


@dataclass
class LineItem:
    """One normalised line from a PO, GRN, or invoice.

    The same shape is used for all three documents; fields that do not
    apply to a document kind simply stay ``None`` (for example a GRN line
    has ``qty_received`` but usually no ``rate``).
    """

    sku: Optional[str] = None
    description: Optional[str] = None
    hsn: Optional[str] = None
    qty: Optional[Decimal] = None
    qty_received: Optional[Decimal] = None
    previously_invoiced: Decimal = Decimal("0")
    rate: Optional[Decimal] = None
    gst_rate: Optional[Decimal] = None
    declared_total: Optional[Decimal] = None
    raw: dict = field(default_factory=dict)

    @property
    def label(self) -> str:
        """Short human-readable identifier used in issue details."""
        if self.sku:
            return str(self.sku)
        if self.description:
            return str(self.description)
        if self.hsn:
            return "HSN %s" % self.hsn
        return "line"

    def match_keys(self) -> list:
        """Ordered identity keys, strongest first, for cross-document matching.

        SKU is the strongest identity.  Next is HSN combined with the
        normalised description, then description alone, then HSN alone.
        """
        keys = []
        if self.sku:
            keys.append(("sku", str(self.sku).strip().upper()))
        description = normalise_text(self.description)
        if self.hsn and description:
            keys.append(("hsn_desc", str(self.hsn).strip(), description))
        if description:
            keys.append(("desc", description))
        if self.hsn:
            keys.append(("hsn", str(self.hsn).strip()))
        return keys


@dataclass
class Document:
    """A normalised PO, GRN, or invoice (header fields plus line items)."""

    kind: str  # "po", "grn", or "invoice"
    raw: dict = field(default_factory=dict)
    po_no: Optional[str] = None
    invoice_no: Optional[str] = None
    grn_nos: list = field(default_factory=list)
    vendor: Optional[str] = None
    gstin: Optional[str] = None
    supplier_state: Optional[str] = None
    place_of_supply: Optional[str] = None
    date: Optional[str] = None
    total: Optional[Decimal] = None
    declared_taxable: Optional[Decimal] = None
    declared_gst: Optional[Decimal] = None
    declared_cgst: Optional[Decimal] = None
    declared_sgst: Optional[Decimal] = None
    declared_igst: Optional[Decimal] = None
    declared_round_off: Optional[Decimal] = None
    amount_in_words: Optional[str] = None
    items: list = field(default_factory=list)


def normalise_text(value: Any) -> str:
    """Lower-case, collapse whitespace, and drop punctuation for matching."""
    if value is None:
        return ""
    text = str(value).lower()
    cleaned = "".join(ch if ch.isalnum() or ch.isspace() else " " for ch in text)
    return " ".join(cleaned.split())
