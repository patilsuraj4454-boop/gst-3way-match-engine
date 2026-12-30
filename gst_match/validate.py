"""Validation helpers: GSTIN, state codes, dates, vendor names, words.

Everything here is pure and deterministic: no network calls and no use of
the current date, so results are reproducible in tests and audits.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Optional

from .models import normalise_text

# GST state codes (first two digits of a GSTIN) mapped to the common
# abbreviation and the state / UT name.  Codes 97 and 99 are the special
# "other territory" / "centre jurisdiction" codes.
STATE_CODES = {
    "01": ("JK", "Jammu and Kashmir"),
    "02": ("HP", "Himachal Pradesh"),
    "03": ("PB", "Punjab"),
    "04": ("CH", "Chandigarh"),
    "05": ("UK", "Uttarakhand"),
    "06": ("HR", "Haryana"),
    "07": ("DL", "Delhi"),
    "08": ("RJ", "Rajasthan"),
    "09": ("UP", "Uttar Pradesh"),
    "10": ("BR", "Bihar"),
    "11": ("SK", "Sikkim"),
    "12": ("AR", "Arunachal Pradesh"),
    "13": ("NL", "Nagaland"),
    "14": ("MN", "Manipur"),
    "15": ("MZ", "Mizoram"),
    "16": ("TR", "Tripura"),
    "17": ("ML", "Meghalaya"),
    "18": ("AS", "Assam"),
    "19": ("WB", "West Bengal"),
    "20": ("JH", "Jharkhand"),
    "21": ("OD", "Odisha"),
    "22": ("CG", "Chhattisgarh"),
    "23": ("MP", "Madhya Pradesh"),
    "24": ("GJ", "Gujarat"),
    "25": ("DD", "Daman and Diu"),
    "26": ("DN", "Dadra and Nagar Haveli and Daman and Diu"),
    "27": ("MH", "Maharashtra"),
    "28": ("AP", "Andhra Pradesh (old)"),
    "29": ("KA", "Karnataka"),
    "30": ("GA", "Goa"),
    "31": ("LD", "Lakshadweep"),
    "32": ("KL", "Kerala"),
    "33": ("TN", "Tamil Nadu"),
    "34": ("PY", "Puducherry"),
    "35": ("AN", "Andaman and Nicobar Islands"),
    "36": ("TS", "Telangana"),
    "37": ("AP", "Andhra Pradesh"),
    "38": ("LA", "Ladakh"),
    "97": ("OT", "Other Territory"),
    "99": ("CJ", "Centre Jurisdiction"),
}

_GSTIN_RE = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][A-Z0-9]Z[A-Z0-9]$")
_CHECKSUM_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def normalise_state(value: Any) -> Optional[str]:
    """Normalise a state reference to its two-digit GST state code.

    Accepts a code (``"27"`` or ``27``), an abbreviation (``"MH"``), a
    full name (``"Maharashtra"``), or a combined form
    (``"27-Maharashtra"``).  Returns ``None`` when unrecognised.
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    leading = re.match(r"^(\d{1,2})\b", text)
    if leading:
        code = leading.group(1).zfill(2)
        return code if code in STATE_CODES else None
    upper = text.upper()
    # Old Andhra Pradesh code 28 shares the AP abbreviation with the
    # current code 37; prefer the current one.
    if upper == "AP":
        return "37"
    for code, (abbr, name) in STATE_CODES.items():
        if upper == abbr or upper == name.upper():
            return code
    return None


def gstin_checksum_char(first_fourteen: str) -> str:
    """Compute the GSTIN check character for the first 14 characters.

    The published algorithm maps each character to its position in
    ``0-9A-Z``, multiplies alternately by 1 and 2 (starting with 1),
    folds each product into quotient-plus-remainder base 36, and picks
    the character that brings the total to a multiple of 36.
    """
    total = 0
    factor = 1
    for char in first_fourteen.upper():
        product = factor * _CHECKSUM_ALPHABET.index(char)
        factor = 2 if factor == 1 else 1
        total += (product // 36) + (product % 36)
    return _CHECKSUM_ALPHABET[(36 - (total % 36)) % 36]


def validate_gstin(gstin: Any) -> list:
    """Validate a GSTIN's format and checksum.

    Returns a list of ``(code, detail)`` problems; an empty list means
    the GSTIN is structurally valid.  This checks structure only -- it
    cannot confirm the registration is active on the GST portal.
    """
    if gstin is None or str(gstin).strip() == "":
        return [("GSTIN_INVALID", "GSTIN is missing")]
    value = str(gstin).strip().upper()
    if len(value) != 15 or not _GSTIN_RE.match(value):
        return [
            (
                "GSTIN_INVALID",
                "GSTIN %r does not match the 15-character format "
                "(2-digit state, 10-character PAN, entity code, Z, checksum)"
                % value,
            )
        ]
    problems = []
    if value[:2] not in STATE_CODES:
        problems.append(
            ("GSTIN_INVALID", "GSTIN %s has unknown state code %s" % (value, value[:2]))
        )
    expected = gstin_checksum_char(value[:14])
    if value[14] != expected:
        problems.append(
            (
                "GSTIN_CHECKSUM_MISMATCH",
                "GSTIN %s checksum character is %s, expected %s"
                % (value, value[14], expected),
            )
        )
    return problems


def gstin_state_code(gstin: Any) -> Optional[str]:
    """Return the state code embedded in a GSTIN, or ``None``."""
    if gstin is None:
        return None
    value = str(gstin).strip()
    if len(value) >= 2 and value[:2].isdigit() and value[:2] in STATE_CODES:
        return value[:2]
    return None


_DATE_FORMATS = (
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%d-%m-%Y",
    "%d/%m/%Y",
    "%d-%b-%Y",
    "%d %b %Y",
    "%d %B %Y",
    "%b %d, %Y",
    "%B %d, %Y",
)


def parse_date(value: Any) -> Optional[date]:
    """Parse a date in ISO or common Indian formats; ``None`` if invalid."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    # Trim a trailing time component from ISO timestamps.
    text = text.split("T")[0].strip()
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


_LEGAL_SUFFIXES = {
    "private", "pvt", "limited", "ltd", "llp", "inc", "company", "co",
    "corporation", "corp", "and", "&",
}


def normalise_vendor(name: Any) -> str:
    """Normalise a vendor name for comparison.

    Case, punctuation, and legal-form suffixes (Pvt Ltd, LLP, ...) are
    ignored, so ``"Acme Pvt. Ltd."`` and ``"ACME"`` compare equal.
    """
    tokens = [t for t in normalise_text(name).split() if t not in _LEGAL_SUFFIXES]
    return " ".join(tokens)


_SMALL_WORDS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40,
    "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}
_SCALE_WORDS = {
    "thousand": 1_000,
    "lakh": 100_000,
    "lac": 100_000,
    "crore": 10_000_000,
    "million": 1_000_000,
    "billion": 1_000_000_000,
}
_FILLER_WORDS = {"rupees", "rupee", "rs", "inr", "only", "and", "the"}


def _words_to_number(words: list) -> Optional[Decimal]:
    """Convert English number words (Indian or international) to a number."""
    total = 0
    current = 0
    seen_any = False
    for word in words:
        if word in _FILLER_WORDS:
            continue
        if word in _SMALL_WORDS:
            current += _SMALL_WORDS[word]
            seen_any = True
        elif word == "hundred":
            current = (current or 1) * 100
            seen_any = True
        elif word in _SCALE_WORDS:
            total += (current or 1) * _SCALE_WORDS[word]
            current = 0
            seen_any = True
        else:
            return None
    if not seen_any:
        return None
    return Decimal(total + current)


def parse_amount_in_words(text: Any) -> Optional[Decimal]:
    """Parse an invoice amount-in-words string into a Decimal amount.

    Handles the Indian system (lakh / crore) and an optional paise part,
    for example ``"Rupees Fifty Three Thousand One Hundred Only"`` or
    ``"One Lakh and Fifty Paise"``.  Returns ``None`` if unparseable.
    """
    if text is None:
        return None
    cleaned = normalise_text(text)
    if not cleaned:
        return None
    rupees_part = cleaned
    paise = Decimal("0")
    if "paise" in cleaned:
        rupees_part, _, paise_part = cleaned.partition("paise")
        # The paise words sit at the end of the rupees segment when the
        # phrasing is "... and Fifty Paise"; split them back out by
        # re-reading: everything after the last scale/small boundary is
        # ambiguous, so instead split on the filler "and" nearest the end.
        rupees_part = rupees_part.strip()
        # paise_part is whatever followed the word "paise" (usually "only").
        del paise_part
        tokens = rupees_part.split()
        # Take trailing number words (at most two: tens + units, or a
        # teen) as the paise amount when an "and" precedes them.
        if "and" in tokens:
            idx = len(tokens) - 1 - tokens[::-1].index("and")
            paise_words = tokens[idx + 1:]
            candidate = _words_to_number(paise_words)
            if candidate is not None and candidate < 100:
                paise = candidate
                rupees_part = " ".join(tokens[:idx])
    rupees = _words_to_number(rupees_part.split())
    if rupees is None:
        return None
    return rupees + (paise / Decimal("100"))
