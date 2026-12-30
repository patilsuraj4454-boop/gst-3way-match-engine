"""Entry point for the PO / GRN / invoice 3-way match CLI.

Usage:
    python3 main.py samples/po.json samples/grn.json samples/invoice.json --seen Acme:INV-9
    python3 main.py samples/po.json samples/grn.json samples/invoice.txt --format text

See ``python3 main.py --help`` for tolerance and format options.
"""

import sys

from gst_match.cli import main

if __name__ == "__main__":
    sys.exit(main())
