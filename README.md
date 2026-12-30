# B2B 3-Way Match: GST & Invoice Reconciliation Engine

A dependency-free Python engine that reconciles a vendor invoice against
the purchase order (PO) that authorised it and the goods receipt note
(GRN) that proves delivery, before the invoice is approved for payment.
All money arithmetic uses `Decimal`, so paise-level results are
deterministic and reproducible.


## Quickstart

```bash
git clone <repo-url> && cd gst-3way-match-engine
python3 app.py            # dashboard + API on http://localhost:8000
```

No dependencies (Python 3.10+ standard library only). Set `PORT` to change the port.

```bash
curl localhost:8000/api/health
curl localhost:8000/api/sample
# PO / GRN / invoice may each be a JSON object or "key: value" text:
curl -X POST localhost:8000/api/reconcile -H 'Content-Type: application/json' -d '{
  "po": {"po_no":"PO-101","vendor":"Acme","qty":100,"rate":500,"hsn":"8471","gst_rate":18},
  "grn": {"po_no":"PO-101","qty":90},
  "invoice": "po_no: PO-101\ninvoice_no: INV-10\nvendor: Acme\nqty: 90\nrate: 500\nhsn: 8471\ngst_rate: 18\ntotal: 53100"
}'
```

Docker: `docker build -t gst-3way-match . && docker run -p 8000:8000 gst-3way-match`

Tests: `python3 -m unittest discover -s tests -v`
## The problem

In B2B accounts payable, paying an invoice just because it arrived is how
money leaks: vendors bill for more units than were delivered, charge a
higher rate than quoted, apply the wrong GST rate or the wrong tax head
(CGST/SGST instead of IGST), send the same invoice twice, or make plain
arithmetic errors. Catching these by eye does not scale past a handful of
invoices a month, and a wrong GST treatment also breaks input tax credit
(ITC) claims later.

## What a 3-way match is

Three documents must agree before payment:

1. **Purchase Order (PO)** — what was ordered, from whom, at what rate,
   with which HSN code and GST rate.
2. **Goods Receipt Note (GRN)** — what actually arrived in the warehouse.
   Deliveries are often partial, so several GRNs can accumulate against
   one PO.
3. **Vendor Invoice** — what the vendor is asking to be paid.

The engine checks, among other things: invoiced quantity never exceeds
cumulative received quantity (net of quantities already invoiced) or the
ordered quantity; the invoiced rate equals the PO rate; HSN and GST rate
match the PO; the vendor and GSTIN match; the invoice is not a duplicate
of one already paid; dates are in a sane order; and the invoice's own
arithmetic (taxable value, tax split, total, amount in words) is correct.

The result is `MATCH` (clear for payment) or `EXCEPTION` with a list of
coded issues, each carrying a severity: `error` and `warning` block
payment, `info` is a note only (for example a rupee round-off, or a PO
line that simply has not been invoiced yet).

## Features

- **Single-line and multi-line documents.** Line items are matched across
  PO, GRN, and invoice by SKU, falling back to HSN + description, then
  description, then HSN.
- **Partial GRNs.** A GRN document may carry a `receipts` list (or be a
  list of GRN documents); received quantities are summed per line.
  `previously_invoiced` per line is netted off before comparing.
- **GST split.** Supplier state (declared, or taken from the GSTIN
  prefix) vs place of supply decides intra-state CGST + SGST or
  inter-state IGST. Declared tax heads on the invoice are checked
  against the computed split. State values accept codes (`"27"`),
  abbreviations (`"MH"`), or names (`"Maharashtra"`).
- **GSTIN validation.** 15-character format, state-code sanity, and the
  official mod-36 checksum character; PO vs invoice GSTIN agreement.
- **Tolerances.** Configurable allowances for rate (absolute or percent
  of PO rate), quantity, and totals — via `ToleranceConfig`, a plain
  dict, or CLI flags.
- **Round-off handling.** A declared `round_off` field is honoured, and
  a total rounded to the nearest rupee (within the round-off limit,
  default Rs 1) is accepted with an `info` note instead of an exception.
- **Vendor and date checks.** Vendor names compare ignoring case and
  legal suffixes (`Pvt Ltd`, `LLP`, ...). Invoice-before-PO and similar
  date ordering problems are flagged; ISO and `DD/MM/YYYY` dates parse.
- **Amount in words.** Optional check that parses the Indian system
  (lakh / crore, plus paise) and compares against the invoice total.
- **Duplicate detection.** Pass already-paid `(vendor, invoice_no)`
  pairs; matching ignores vendor case/suffixes.
- **JSON and plain-text input**, **JSON and text output** (`--format`).
- **Standard library only.** No third-party packages to install.

## Input formats

Each document may be a Python `dict`, a path to a JSON file, a path to a
plain-text file, or raw text/JSON passed directly to `reconcile()`.

### Single-line JSON (original format, unchanged)

```json
// samples/po.json
{ "po_no": "PO-101", "vendor": "Acme", "qty": 100, "rate": 500,
  "hsn": "8471", "gst_rate": 18 }

// samples/grn.json
{ "po_no": "PO-101", "qty": 90 }

// samples/invoice.json
{ "po_no": "PO-101", "invoice_no": "INV-9", "vendor": "Acme",
  "qty": 100, "rate": 550, "hsn": "8473", "gst_rate": 18, "total": 64900 }
```

### Multi-line JSON

```json
// samples/po_multiline.json (abridged)
{
  "po_no": "PO-202", "po_date": "2026-01-05",
  "vendor": "Acme Traders Pvt Ltd", "vendor_gstin": "27AAPFU0939F1ZV",
  "vendor_state": "27", "place_of_supply": "27",
  "items": [
    { "sku": "KB-1", "description": "Keyboard", "hsn": "8471",
      "qty": 10, "rate": 1000, "gst_rate": 18 },
    { "sku": "MS-2", "description": "Mouse", "hsn": "8471",
      "qty": 20, "rate": 500, "gst_rate": 18 }
  ]
}
```

A GRN with partial deliveries lists its receipts; received quantities
are summed per SKU (`samples/grn_multiline.json`):

```json
{
  "po_no": "PO-202",
  "receipts": [
    { "grn_no": "GRN-1", "items": [ { "sku": "KB-1", "qty_received": 10 },
                                    { "sku": "MS-2", "qty_received": 12 } ] },
    { "grn_no": "GRN-2", "items": [ { "sku": "MS-2", "qty_received": 8 } ] }
  ]
}
```

The invoice may declare its own tax breakup for verification
(`samples/invoice_multiline.json`): `taxable`, `cgst`, `sgst`, `igst`,
`gst_amount`, `round_off`, `total`, and `amount_in_words`. A header-level
`gst_rate` applies to any line that does not carry its own. Common field
aliases are accepted (`supplier` for `vendor`, `unit_price` for `rate`,
`qty_received`/`received_qty`, `invoice_number`, and so on).

### Plain text

One `key: value` pair per line. Multi-line documents use one `item:`
line per line item, with `key=value` fields separated by `|`:

```text
po_no: PO-101
invoice_no: INV-10
vendor: Acme
qty: 90
rate: 500
hsn: 8471
gst_rate: 18
total: 53100
```

```text
po_no: PO-202
invoice_no: INV-202
vendor: Acme Traders
item: sku=KB-1 | description=Keyboard | qty=10 | rate=1000 | hsn=8471 | gst_rate=18
item: sku=MS-2 | description=Mouse | qty=20 | rate=500 | hsn=8471 | gst_rate=18
total: 23600
```

## Run / CLI

```bash
# Exception case: over-billed qty/rate, wrong HSN, duplicate invoice
python3 main.py samples/po.json samples/grn.json samples/invoice.json --seen Acme:INV-9

# Clean text invoice
python3 main.py samples/po.json samples/grn.json samples/invoice.txt

# Multi-line, partial GRNs, human-readable report
python3 main.py samples/po_multiline.json samples/grn_multiline.json \
    samples/invoice_multiline.json --format text

# Tolerances: allow Rs 5/unit rate drift and 1 unit quantity drift
python3 main.py po.json grn.json invoice.json \
    --rate-tolerance 5 --qty-tolerance 1 --total-tolerance 1

python3 main.py --help
python3 -m unittest discover -s tests -v
```

`--seen` takes one or more `Vendor:InvoiceNo` values already paid.
`--format` is `json` (default) or `text`. Tolerance flags:
`--rate-tolerance`, `--rate-tolerance-pct`, `--qty-tolerance`,
`--total-tolerance`, `--round-off-limit`. The process exits `0` whenever
a match completes (MATCH or EXCEPTION — an exception is a finding, not a
program failure) and `2` on unreadable input.

### Library use

```python
from gst_match import reconcile, render_text   # or: from matcher import reconcile

result = reconcile("po.json", "grn.json", "invoice.json",
                   seen_invoices={("Acme", "INV-9")},
                   tolerances={"rate_percent": 1})
print(result["status"])          # "MATCH" or "EXCEPTION"
print(result["computed"])        # taxable / gst / cgst / sgst / igst / total
print(render_text(result))       # plain-text summary
```

`matcher.py` remains as a compatibility shim re-exporting `reconcile`,
`parse_text`, and `load_doc`, so older imports keep working.

## Sample output

`python3 main.py samples/po.json samples/grn.json samples/invoice.json --seen Acme:INV-9`
(abridged):

```json
{
  "status": "EXCEPTION",
  "computed": {
    "taxable": 55000.0, "gst": 9900.0, "cgst": 0.0, "sgst": 0.0,
    "igst": 0.0, "tax_type": "UNKNOWN", "round_off": 0.0, "total": 64900.0
  },
  "issues": [
    { "code": "DUPLICATE_INVOICE", "severity": "error",
      "detail": "invoice INV-9 from Acme already seen/paid" },
    { "code": "QTY_EXCEEDS_GRN", "severity": "error", "line": "HSN 8473",
      "detail": "invoiced 100 > received 90" },
    { "code": "RATE_OVERCHARGE", "severity": "error", "line": "HSN 8473",
      "detail": "invoice rate 550 vs PO rate 500" },
    { "code": "HSN_MISMATCH", "severity": "error", "line": "HSN 8473",
      "detail": "invoice HSN 8473 vs PO 8471" }
  ]
}
```

`--format text` on the multi-line samples:

```text
3-WAY MATCH REPORT
==================
Status        : MATCH
PO            : PO-202
GRN           : GRN-1, GRN-2
Invoice       : INV-202
Vendor        : Acme Traders

Line                Inv qty  Rec qty   PO qty         Rate      Taxable          GST
------------------------------------------------------------------------------------
KB-1                     10       10       10     1,000.00    10,000.00     1,800.00
MS-2                     20       20       20       500.00    10,000.00     1,800.00

Taxable value : 20,000.00
CGST          : 1,800.00
SGST          : 1,800.00
Computed total: 23,600.00

Issues: none -- invoice is clear for payment.
```

Note `tax_type: "UNKNOWN"` in the first sample: the single-line samples
carry no state data, so no CGST/SGST vs IGST split is asserted. Missing
state data is not treated as an exception; supply `vendor_state` /
`place_of_supply` (or GSTINs) to enable the split checks.

## GST split logic

1. **Supplier state** — invoice `vendor_state`/`supplier_state`, else the
   first two digits of the invoice GSTIN, else the PO's equivalents.
2. **Place of supply** — invoice `place_of_supply`, else the PO's
   `place_of_supply`/`buyer_state`.
3. Same state → **intra-state**: GST is split half CGST, half SGST (the
   odd paisa, if any, goes to SGST so the halves sum to the GST total).
   Different states → **inter-state**: the whole amount is IGST.
4. If the invoice declares `cgst`/`sgst`/`igst` amounts, they must match
   the computed heads within the total tolerance, and charging the wrong
   head entirely (IGST on an intra-state supply, or CGST/SGST on an
   inter-state supply) raises `TAX_HEAD_MISMATCH`.

Per-line GST is `qty x rate x gst_rate%` summed across lines, so mixed
GST rates on one invoice are handled.

## Issue codes

| Code | Severity | Meaning |
|---|---|---|
| `PO_MISMATCH` | error | Invoice references a different PO number |
| `GRN_PO_MISMATCH` | error | GRN references a different PO number |
| `VENDOR_MISMATCH` | error / warning | Invoice (error) or GRN (warning) vendor differs from PO vendor |
| `GSTIN_INVALID` | error | GSTIN fails the 15-character format or has an unknown state code |
| `GSTIN_CHECKSUM_MISMATCH` | error | GSTIN check character does not match the computed checksum |
| `GSTIN_STATE_MISMATCH` | warning | GSTIN state prefix differs from declared supplier state |
| `GSTIN_MISMATCH` | error | Invoice GSTIN differs from PO GSTIN |
| `DATE_UNPARSEABLE` | info | A date value could not be parsed, so date checks were skipped for it |
| `INVOICE_BEFORE_PO` | error | Invoice date is before the PO date |
| `GRN_BEFORE_PO` | warning | GRN date is before the PO date |
| `INVOICE_BEFORE_GRN` | info | Invoice dated before goods were received |
| `DUPLICATE_INVOICE` | error | Same vendor + invoice number already seen/paid |
| `QTY_EXCEEDS_GRN` | error | Invoiced qty exceeds cumulative received qty (net of previously invoiced) |
| `QTY_EXCEEDS_PO` | error | Invoiced qty exceeds ordered qty |
| `LINE_NOT_ON_PO` | error | Invoice line has no matching PO line |
| `LINE_NOT_INVOICED` | info | PO line not on this invoice (normal for partial invoicing) |
| `RATE_OVERCHARGE` | error | Invoice rate above PO rate beyond tolerance |
| `RATE_UNDERCHARGE` | warning | Invoice rate below PO rate beyond tolerance |
| `HSN_MISMATCH` | error | Invoice HSN differs from PO HSN |
| `HSN_MISSING` | warning | Invoice line has no HSN while the PO line does |
| `GST_RATE_MISMATCH` | error | Invoice GST rate differs from PO GST rate |
| `LINE_TOTAL_MISMATCH` | error | Declared line total differs from computed line total |
| `TAXABLE_MISMATCH` | error | Declared taxable value differs from computed |
| `GST_AMOUNT_MISMATCH` | error | Declared GST amount differs from computed |
| `TAX_HEAD_MISMATCH` | error | Declared CGST/SGST/IGST heads differ from the computed split |
| `TOTAL_MISMATCH` | error | Invoice total missing or differs from computed beyond tolerance/round-off |
| `ROUND_OFF_APPLIED` | info | Total accepted as rounded to the nearest rupee |
| `AMOUNT_WORDS_MISMATCH` | warning | Amount in words differs from the invoice total |
| `AMOUNT_WORDS_UNPARSEABLE` | info | Amount in words could not be parsed |

## Architecture

```text
main.py                 CLI entry point (thin wrapper)
matcher.py              compatibility shim re-exporting the public API
gst_match/
  __init__.py           public API surface
  models.py             dataclasses: Document, LineItem, Issue,
                        ToleranceConfig; Decimal helpers
  parser.py             JSON / plain-text loading, field-alias
                        normalisation, GRN receipt aggregation
  validate.py           GSTIN format + checksum, state codes, date
                        parsing, vendor normalisation, amount-in-words
  engine.py             line matching and all reconciliation checks
  report.py             JSON and plain-text rendering, Indian
                        digit-grouping for amounts
  cli.py                argparse front end (--seen, --format, tolerances)
samples/                single-line and multi-line example documents
tests/
  test_matcher.py       original single-line behaviour
  test_features.py      multi-line, GST split, GSTIN, tolerances,
                        round-off, dates, words, reporting, CLI
```

Data flow: `parser.normalise_document` turns any input shape into a
`Document` of `LineItem`s → `engine.reconcile` runs header, per-line,
and totals checks, accumulating `Issue`s → `report` renders the result
dict as JSON or text. The engine is pure: no file writes, no network, no
clock dependence.

## Dashboard

`dashboard.html` is a single-file, offline visual companion — open it
directly in a browser, no server, build step, or network needed (all CSS
and JavaScript are inline). It presents four sample Indian vendor
invoices in a purchase-ledger layout:

- an invoice selector that swaps the whole view between a clean match,
  a quantity/rate/HSN/GST-rate exception case, an inter-state IGST case
  with a warning, and a duplicate-invoice case;
- a three-column PO vs GRN vs invoice comparison, line by line, with
  disagreeing invoice cells shaded;
- a match-status stamp, invoice total, exception counts, and amount at
  risk;
- a bar chart of PO / GRN / invoice amounts (taxable value plus GST);
- an exception list filterable by type (Quantity, Rate, Tax, Document,
  Arithmetic) and by severity (error / warning / info); and
- a GST breakup ledger — taxable value, CGST, SGST, IGST, round-off,
  and total — with an input-tax-credit / payment-blocked note.

The dashboard uses its own built-in sample data to illustrate the
engine's concepts; it does not read the `samples/` files or call the
Python code.

## Limitations and roadmap

- GSTIN checks are structural (format + checksum). They cannot confirm
  a registration is active, or that the invoice appears in GSTR-2B —
  that needs GST portal / GSP integration.
- No OCR or PDF parsing; invoices must arrive as JSON or plain text.
  A PDF/OCR front end could feed the same `reconcile()` API.
- HSN validation is agreement-with-PO only; there is no HSN master to
  verify that a code exists or that its GST rate is the statutory one.
- Reverse-charge (RCM), TDS, credit/debit notes, e-invoice IRN
  verification, and multi-currency invoices are not modelled yet.
- Duplicate detection relies on the caller supplying the already-paid
  set; there is no persistent invoice ledger.
- Line matching is exact-key based (SKU / HSN / description). Fuzzy
  description matching for vendor-renamed items is a possible extension,
  deliberately left out to keep results deterministic.

## Local ML

Standard-library models trained in-process on bundled examples — no
API key or extra packages needed:

- **Logistic regression** over rate/qty deviations, issue counts,
  amount outlier z-score, round amounts and duplicate signals gives
  an anomaly/fraud probability with reasons.
- **TF-IDF cosine similarity** plus amount/vendor closeness flags
  likely duplicate invoices against `history` / `seen_invoices`.

`POST /api/reconcile` includes an `ml` section; `POST /api/ml/score`
returns only the ML score. Scores are decision support; the
deterministic match remains the payment source of truth.


## Production readiness

Live-wired MVP: `python3 app.py` serves the dashboard, `/health`, and JSON APIs; Docker and CI are included. Enterprise production still requires external setup: No live GSTN/GSP, OCR/PDF ingestion, ERP ledger or SSO; GSTIN checks are structural only. Add authentication, a managed database, secrets management, observability and backups before handling real customer data.
