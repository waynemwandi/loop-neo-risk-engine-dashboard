# Data profile and V1 interpretation

Profiled the 126 local JSON/HTML exports, including 12 August, 15 October and
17 December 2026, and both sheets in the supplied NEO Master. No source workbook
or email was edited. The cleaned database retains raw values and provenance.

## Reports

- 126 report dates from 12 August through 17 December 2026. The available exports
  do not include 2 or 16 December. This does not prove they were never sent.
- All 126 have the same eight table schemas. Each table has an extra row-index
  column with a blank header, retained in the raw record.
- Reports cover Saturdays and Sundays. The V1 calendar expects every calendar
  date, including holidays; it applies no assumed business-day exclusions.
- 124 reports arrived on the next calendar day; two arrived two days later.
  Receipt times ranged from 09:31:04 to 13:02:38 Nairobi time. A provisional
  next-day 14:00 deadline allows for the observed intraday variation. It is
  configurable and is not a confirmed reporting SLA.
- Empty tables are real: each of the first seven sections is empty in at least
  some reports. Empty sections are stored with row count zero, not mistaken for
  a missing email or asserted to prove zero underlying risk.
- There are 76 valid rule IDs across all report sections, plus the literal `-`
  placeholder. The placeholder is retained but excluded from distinct rule IDs.
- Coverage's triggered-rule totals do not always reconcile to the detail lists.
  For 17 December, Consumer coverage says 15 rules while Consumer detail names
  ten; Merchant coverage says seven and Merchant detail names seven. The UI
  distinguishes identified rule IDs from separately reported coverage totals.

## Supported investigations

| Source section | Grain and suitable use | Limit |
| --- | --- | --- |
| Consumer/Merchant rule hits | Report date × segment × reported rule; counts and amounts | Not unique transactions or confirmed breaches; rules may overlap |
| Customer-type coverage | Report date × segment; affected-user and rule counts | Do not sum daily counts as unique customers; scope can differ from rule detail |
| Top-ten consumers/merchants | Customer appearances, reported rule(s), KYC level, cluster, hits and amount | Truncated lists; not all affected customers; cluster is source-reported |
| Top-20 rule/type/segment | Reported transaction-type mix and supporting rows | Truncated view; do not add its counts to rule totals |
| Consecutive triggers | Rolling 14-day customer observations | No segment/rule attribution; rolling amounts cannot be added across dates |
| Dormant rules | Explicit dormant-rule snapshot with reported last-triggered date | Not inferred from absent rule hits; preserve contradictory source claims |

Amounts are retained as supplied and displayed without an assumed currency.
The raw JSON retains exact source number strings; SQLite numeric columns support
exploration and may use floating-point arithmetic. They are not accounting data.
There is no transaction ledger, incident disposition, loss, confirmed fraud,
block/reject outcome, full affected-customer population, or device/IP evidence.

## NEO Master

The supplied `NEO Risk Rules Master 15-Dec-26.xlsx` contains:

- **NEO checklist:** 244 rows, 244 rule/operation pairs and 79 distinct rule IDs.
- **Workbook wording:** 303 rows, 303 rule/operation pairs and 97 distinct rule IDs.
- All checklist pairs appear in the wording sheet. 59 wording operations have
  no checklist counterpart. The wording marks 244 operations `1-valid` and 59
  `2-invalid`; those statuses are retained, not treated as live verification.
- Both sheets are imported: **547 source rows**, **303 distinct operations**,
  **97 distinct rules**. Parameters are child rows, not flattened into one value
  per rule. Different operations are legitimate configurations, not duplicates.
- Checklist gaps: 212 channels, 133 products/routes, 126 time windows and 99
  customer groups are blank/placeholder; four directions are unspecified.
  Production verification provenance is blank for 243 checklist rows.

Confirmed examples requiring rule-owner review:

| Rule / operation | Wording | Parameter / other field |
| --- | --- | --- |
| RTM110 / 420 | Consumer PesaLink single amount > KES 100,000 for USSD | `single_mu GT 10`; `bus_cnl EQ USD` while Channel says USSD |
| RTM109 / 417 | Consumer PesaLink cumulative outgoing **count** > 500 | `amt_count GT 2`, described as transaction **amount**; `bus_cnl EQ USD` |
| ETM001 / 266 | Single transaction limit cannot exceed KES 150,000 | `single_mu GT 250,000` |

No value is selected as authoritative or silently corrected. The importer flags
numeric prompt/parameter differences, Warning value differences, unparsed
parameter text, missing configuration fields, invalid status, source-sheet
coverage gaps and contradictory actions. These flags are review heuristics,
not a complete semantic validation of every configuration.

Categories are separate, transparent keyword-derived tags: single amount,
cumulative amount, frequency/velocity, KYC/eligibility, list screening,
dormancy/reactivation and behaviour/concentration. A rule can have several tags.
Unmatched intent remains Unclassified. These tags describe documented intent;
they cannot establish what Production does or does not cover. Original wording,
parameters and the categorization basis remain visible for each source row.

The Master is a snapshot with no effective-date history. V1 links it by Rule ID
for investigation and does not claim it was effective on older report dates.
Configured channels/products/actions are shown separately from source-reported
transaction-type observations. A configured `99-refuse` action is not evidence
that any reported payment was refused.

## Completeness and recovery

- **Received:** email source present and all eight tables processed.
- **Processing Failed:** source received but validation/parsing failed; error and
  original path are stored. Failed files are retried on the next ingestion.
- **Pending:** expected date has not passed its delivery deadline and no report
  has arrived.
- **Missing:** deadline passed and no report is stored for that date.

Missing/failed dates have no activity values; chart paths break rather than
substituting zero. Missing source fields remain null and raw values are retained.
Normalized header labels and quality findings are recorded, not silently fixed.

Latest-received source wins when different messages cover the same report date;
older sources stay in SQLite. A failed newer source is visible as failed rather
than silently replaced by an older successful one. The calendar starts at the
earliest available report unless REPORTING_START_DATE is set; it cannot assert
completeness before that date.
