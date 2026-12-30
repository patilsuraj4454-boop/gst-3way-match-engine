"""Command-line interface for the 3-way match engine.

Examples:
    python3 main.py samples/po.json samples/grn.json samples/invoice.json --seen Acme:INV-9
    python3 main.py samples/po.json samples/grn.json samples/invoice.txt --format text
    python3 main.py po.json grn.json invoice.json --rate-tolerance 1 --qty-tolerance 0
"""

from __future__ import annotations

import argparse
import sys
from typing import Optional, Sequence

from .engine import reconcile
from .models import ToleranceConfig
from .report import render_json, render_text


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser (kept separate for testability)."""
    parser = argparse.ArgumentParser(
        description="PO-GRN-Invoice 3-way match with GST split checks"
    )
    parser.add_argument("po", help="purchase order (JSON or plain text)")
    parser.add_argument("grn", help="goods receipt note (JSON or plain text)")
    parser.add_argument("invoice", help="vendor invoice (JSON or plain text)")
    parser.add_argument(
        "--seen",
        nargs="*",
        default=[],
        metavar="VENDOR:INVOICE_NO",
        help="already-paid invoices for duplicate detection, "
             "e.g. --seen Acme:INV-9 Globex:INV-22",
    )
    parser.add_argument(
        "--format",
        choices=("json", "text"),
        default="json",
        help="output format (default: json)",
    )
    parser.add_argument(
        "--rate-tolerance",
        type=float,
        default=None,
        help="allowed per-unit rate difference in rupees (default: 0)",
    )
    parser.add_argument(
        "--rate-tolerance-pct",
        type=float,
        default=None,
        help="allowed rate difference as %% of the PO rate",
    )
    parser.add_argument(
        "--qty-tolerance",
        type=float,
        default=None,
        help="allowed quantity difference in units (default: 0)",
    )
    parser.add_argument(
        "--total-tolerance",
        type=float,
        default=None,
        help="allowed difference on declared totals in rupees (default: 0.01)",
    )
    parser.add_argument(
        "--round-off-limit",
        type=float,
        default=None,
        help="largest difference accepted as rupee round-off (default: 1.00)",
    )
    return parser


def _tolerances_from_args(args: argparse.Namespace) -> ToleranceConfig:
    """Translate CLI tolerance flags into a :class:`ToleranceConfig`."""
    overrides = {}
    if args.rate_tolerance is not None:
        overrides["rate"] = args.rate_tolerance
    if args.rate_tolerance_pct is not None:
        overrides["rate_percent"] = args.rate_tolerance_pct
    if args.qty_tolerance is not None:
        overrides["qty"] = args.qty_tolerance
    if args.total_tolerance is not None:
        overrides["total"] = args.total_tolerance
    if args.round_off_limit is not None:
        overrides["round_off"] = args.round_off_limit
    return ToleranceConfig.coerce(overrides)


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Run the CLI.  Returns 0 on a completed match, 2 on input errors.

    A completed match returns 0 whether the status is MATCH or
    EXCEPTION: an exception is a finding, not a program failure.
    """
    args = build_parser().parse_args(argv)
    seen = set()
    for entry in args.seen:
        if ":" in entry:
            vendor, invoice_no = entry.split(":", 1)
            seen.add((vendor, invoice_no))
        else:
            seen.add(("", entry))
    try:
        result = reconcile(
            args.po,
            args.grn,
            args.invoice,
            seen,
            tolerances=_tolerances_from_args(args),
        )
    except (OSError, ValueError) as error:
        print("error: %s" % error, file=sys.stderr)
        return 2
    if args.format == "text":
        print(render_text(result))
    else:
        print(render_json(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
