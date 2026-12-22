# Financial Crime Risk Monitor

Local Streamlit dashboard with two pages: **Overview** and **Rule Explorer**.
Uses the existing Microsoft Graph scraper, historical report exports, SQLite
and the versioned NEO Risk Rules Master. LOOP colours are used throughout.

## Run

From the project directory in Git Bash:

```bash
# Install once, if needed.
.venv/Scripts/python.exe -m pip install -r requirements.txt

# Import local data, check Outlook, and open the dashboard.
python run_dashboard.py
```

Open **http://127.0.0.1:8501**. Stop with Ctrl+C. The launcher uses `.venv` if your
current Python lacks the dependencies. It never installs packages for you.
For a new environment, create it with `python -m venv .venv` first.

Overview shows rule-summary hits and amounts, activity trends, ranked rules,
the latest dormant snapshot and reporting completeness. Select a KPI or rule
to investigate it in Rule Explorer. Select evidence rows to inspect raw values
and download the original email. Configuration shows every operation; source
fields, parameter discrepancies and workbook updates are expandable.

## Data and refresh

Keep the existing `.env` values:

```dotenv
MICROSOFT_GRAPH_TENANT_ID=your-tenant-id
MICROSOFT_GRAPH_CLIENT_ID=your-app-client-id
MICROSOFT_GRAPH_CLIENT_SECRET=your-client-secret
MICROSOFT_GRAPH_MAILBOX=receiving-mailbox@ncbagroup.com
# Optional overrides:
# NEO_MASTER_PATH=C:/path/to/NEO Master.xlsx
# REPORT_DUE_HOUR=14
# REPORTING_START_DATE=2026-08-12
```

The app needs Microsoft Graph **Mail.Read application permission** with admin
consent and access to the receiving mailbox. A distribution list has no inbox.

The existing Windows task checks at 10:30 Nairobi, hourly for 12 hours and at
logon. Failed runs retry three times, 15 minutes apart. The PC must be awake
and the user logged in; the browser can be closed. Startup also checks Outlook.

```bash
python refresh.py                              # Retrieve and ingest
python refresh.py --local-only                 # Ingest existing exports
python refresh.py --local-only --master "C:/path/to/Master.xlsx"
python refresh.py --install-schedule           # Install/repair native task
python run_dashboard.py --no-schedule          # Local-only viewing
python main.py --date 2026-12-17                # Original scraper still works
```

Refresh scans all matching message metadata to catch late historical reports,
downloads only new/changed bodies, and updates existing records without
duplication. Errors, statistics and timestamps are recorded in SQLite and logs.
Failed sources retry automatically. Older source versions and refresh history
remain available. Daily completeness includes weekends; missing/failed reports
stay unavailable rather than becoming zero activity.

Original exports are in `output/emails/`; structured data and Master snapshots
are in `data/`; timestamped Nairobi-time logs are in `logs/`. These and `.env`
are excluded from Git. The original workbook is never edited. A database backup
from before the cleanup is retained under `data/backups/`.

## Limits and maintenance

Totals use Consumer/Merchant rule summaries only, without adding overlapping
top-ten, top-20 or rolling 14-day sections. Amounts can still overlap between
rules; no unique transaction total or currency is provided. Customer visibility
is limited to published lists. Configured channels/actions are not observed
transaction channels/outcomes. The Master is a snapshot, not configuration
history. Contradictions remain visible. See [data notes](docs/data-notes.md).

The code has one UI (`dashboard.py`), one refresh/scheduling entry point
(`refresh.py`), two data modules (`utils/ingestion.py`, `utils/storage.py`) and
the original scraper helpers. The existing schema is retained to protect history.

Optional focused checks: `.venv/Scripts/python.exe -m unittest discover -s tests -v`.
