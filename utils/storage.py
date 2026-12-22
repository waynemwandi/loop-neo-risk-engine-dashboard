"""Local, auditable SQLite storage. Source rows remain available verbatim."""
from datetime import date, datetime, time, timedelta
from contextlib import contextmanager
from pathlib import Path
import sqlite3
import os
from utils.email_output import EAT

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "data" / "risk_monitor.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS reports (
 id TEXT PRIMARY KEY, report_date TEXT, received_at TEXT, source_path TEXT UNIQUE,
 subject TEXT, mailbox TEXT, message_id TEXT, change_key TEXT, content_hash TEXT,
 status TEXT NOT NULL, error TEXT, processed_at TEXT
);
CREATE INDEX IF NOT EXISTS report_dates ON reports(report_date);
CREATE TABLE IF NOT EXISTS sections (
 report_id TEXT REFERENCES reports(id) ON DELETE CASCADE, section TEXT, row_count INTEGER,
 headers_json TEXT, PRIMARY KEY(report_id,section)
);
CREATE TABLE IF NOT EXISTS records (
 id INTEGER PRIMARY KEY, report_id TEXT REFERENCES reports(id) ON DELETE CASCADE,
 section TEXT, source_row INTEGER, segment TEXT, rule_id TEXT, description TEXT,
 customer_id TEXT, payer_name TEXT, payee_name TEXT, amount REAL, trigger_count INTEGER,
 affected_users INTEGER, triggered_rules INTEGER, transaction_type TEXT, transaction_date TEXT,
 days_triggered INTEGER, kyc_level TEXT, cluster TEXT, unique_rules INTEGER,
 last_triggered TEXT, raw_json TEXT NOT NULL, UNIQUE(report_id,section,source_row)
);
CREATE INDEX IF NOT EXISTS record_rule ON records(rule_id);
CREATE TABLE IF NOT EXISTS record_rules (
 record_id INTEGER REFERENCES records(id) ON DELETE CASCADE, rule_id TEXT,
 PRIMARY KEY(record_id,rule_id)
);
CREATE TABLE IF NOT EXISTS issues (
 id INTEGER PRIMARY KEY, report_id TEXT REFERENCES reports(id) ON DELETE CASCADE,
 section TEXT, source_row INTEGER, detail TEXT
);
CREATE TABLE IF NOT EXISTS refresh_runs (
 id INTEGER PRIMARY KEY, started_at TEXT, finished_at TEXT, kind TEXT, status TEXT,
 fetched INTEGER DEFAULT 0, imported INTEGER DEFAULT 0, unchanged INTEGER DEFAULT 0,
 failed INTEGER DEFAULT 0, error TEXT, log_path TEXT
);
CREATE TABLE IF NOT EXISTS master_versions (
 id TEXT PRIMARY KEY, source_name TEXT, source_path TEXT, snapshot_path TEXT,
 imported_at TEXT, row_count INTEGER, active INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS config_rows (
 id INTEGER PRIMARY KEY, version_id TEXT REFERENCES master_versions(id), sheet TEXT,
 source_row INTEGER, rule_id TEXT, operation_no TEXT, description TEXT, channel TEXT,
 product TEXT, direction TEXT, time_window TEXT, customer_group TEXT, check_type TEXT,
 action TEXT, parameter_status TEXT, category TEXT, category_basis TEXT,
 parameters_text TEXT, prompt TEXT, raw_json TEXT, UNIQUE(version_id,sheet,source_row)
);
CREATE INDEX IF NOT EXISTS config_rule ON config_rows(rule_id);
CREATE TABLE IF NOT EXISTS config_parameters (
 id INTEGER PRIMARY KEY, config_id INTEGER REFERENCES config_rows(id),
 source_line INTEGER, factor TEXT, operator TEXT, value TEXT, raw_text TEXT
);
CREATE TABLE IF NOT EXISTS config_issues (
 id INTEGER PRIMARY KEY, version_id TEXT, config_id INTEGER, rule_id TEXT,
 operation_no TEXT, detail TEXT
);
CREATE VIEW IF NOT EXISTS current_reports AS
 SELECT * FROM (
   SELECT reports.*, ROW_NUMBER() OVER (
     PARTITION BY report_date ORDER BY COALESCE(received_at,'') DESC, id DESC
   ) AS version_rank FROM reports WHERE report_date IS NOT NULL
 ) WHERE version_rank=1;
CREATE VIEW IF NOT EXISTS activity_records AS
 SELECT r.*, p.report_date, p.received_at, p.source_path, p.subject
 FROM records r JOIN current_reports p ON p.id=r.report_id WHERE p.status='Received';
"""


@contextmanager
def connect(path=DB_PATH):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(SCHEMA)
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def reporting_calendar(db, now=None):
    now = now or datetime.now(EAT)
    reports = {row["report_date"]: dict(row) for row in db.execute("SELECT * FROM current_reports")}
    configured = os.getenv("REPORTING_START_DATE")
    start = date.fromisoformat(configured) if configured else (
        date.fromisoformat(min(reports)) if reports else now.date())
    deadline_hour = int(os.getenv("REPORT_DUE_HOUR", "14"))
    if not 0 <= deadline_hour <= 23:
        raise ValueError("REPORT_DUE_HOUR must be between 0 and 23.")
    result = []
    for i in range(max(0, (now.date()-start).days)+1):
        day = start + timedelta(days=i)
        key = day.isoformat()
        report = reports.get(key)
        due = datetime.combine(day+timedelta(days=1), time(deadline_hour), EAT)
        status = report["status"] if report else ("Pending" if now < due else "Missing")
        result.append({"report_date": key, "status": status, "expected_by": due.isoformat(),
                       "received_at": report["received_at"] if report else None,
                       "error": report["error"] if report else None,
                       "source_path": report["source_path"] if report else None,
                       "report_id": report["id"] if report else None})
    return result
