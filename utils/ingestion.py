"""Ingest report exports and versioned NEO configurations without changing source values."""
from collections import defaultdict
from datetime import datetime
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import re
import shutil

from bs4 import BeautifulSoup
from openpyxl import load_workbook

from utils.email_output import EAT
from utils.microsoft_graph_helper import matching_report_date
from utils.storage import ROOT

SECTION_NAMES = {
    "consecutive": "Users with consecutive triggers (14-day)",
    "coverage": "Coverage by customer type",
    "merchant_rules": "Risk Rules Hit by MERCHANTS",
    "consumer_rules": "Risk Rules Hit by CONSUMERS",
    "top_consumers": "Top 10 High-Risk Consumers",
    "top_merchants": "Top 10 High-Risk Merchants",
    "transaction_types": "Top 20 Triggered Risk Rules by Type and Segment",
    "dormant": "Dormant risk rules (30+ days)",
}
RULE_RE = re.compile(r"\b(?:RTM|ETM)\d{3}\b", re.I)
PLACEHOLDERS = {"", "-", "nan", "none", "null", "n/a", "not named", "not stated", "...", "(blank)"}
ALIASES = {"rule_id": "rul_id", "rule_description": "rul_desc", "customer_type": "customer_segment",
           "total_order_amount": "total_ord_amt", "pay_user_no": "pay_usr_no"}


def clean(value):
    text = str(value).strip() if value is not None else ""
    return None if text.lower() in PLACEHOLDERS else text


def normalize_header(value):
    value = re.sub(r"[^a-z0-9]+", "_", value.lower().strip()).strip("_")
    return ALIASES.get(value, value)


def number(value, integer=False):
    text = clean(value)
    if text is None:
        return None
    # Validate grouping rather than accepting ambiguous locale-specific numbers.
    if not re.fullmatch(r"-?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?", text):
        raise ValueError(f"Unrecognized numeric value: {text!r}")
    try:
        value = Decimal(text.replace(",", ""))
    except InvalidOperation:
        raise ValueError(f"Unrecognized numeric value: {text!r}") from None
    if integer and value != value.to_integral_value():
        raise ValueError(f"Non-integer count: {text!r}")
    return int(value) if integer else float(value)


def reported_date(value):
    value = clean(value)
    if value is None:
        return None
    for fmt in ("%Y%m%d", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            continue
    raise ValueError(f"Unrecognized report date: {value!r}")


def identify(table, headers):
    keys = set(headers)
    if "days_triggered" in keys:
        return "consecutive"
    if {"affected_users", "triggered_rules"} <= keys:
        return "coverage"
    if "merchant_trigger_count" in keys:
        return "merchant_rules"
    if "consumer_trigger_count" in keys:
        return "consumer_rules"
    if {"transaction_type", "total_trigger_count"} <= keys:
        return "transaction_types"
    if "last_triggered" in keys:
        return "dormant"
    if {"pay_usr_no", "total_hits", "user_cluster"} <= keys:
        caption = table.find("caption")
        if caption is not None:
            title = caption.get_text(" ", strip=True)
        else:
            # Older/exported HTML can place a title immediately before the table.
            parts = []
            for sibling in table.previous_siblings:
                if getattr(sibling, "name", None) == "table":
                    break
                if getattr(sibling, "name", None) not in {"style", "script"}:
                    parts.append(sibling.get_text(" ", strip=True) if hasattr(sibling, "get_text") else str(sibling))
            title = " ".join(reversed(parts))
        title = re.sub(r"[^a-z0-9]", "", title.casefold())
        if "top10highriskconsumers" in title:
            return "top_consumers"
        if "top10highriskmerchants" in title:
            return "top_merchants"
        raise ValueError("Top-ten table has no Consumer/Merchant caption or heading.")
    raise ValueError(f"Unrecognized report table with headers: {headers}")


def parse_report(export):
    message = export["message"]
    actual_date = matching_report_date(message)
    if actual_date is None or actual_date.isoformat() != export.get("reportDate"):
        raise ValueError("Subject date, sender, recipients or export reportDate do not match.")
    body = message.get("body", {})
    if body.get("contentType", "").lower() != "html":
        raise ValueError("Structured ingestion requires the original HTML body.")
    soup = BeautifulSoup(body["content"], "html.parser")
    sections, rows, issues = {}, [], []
    for table in soup.find_all("table"):
        trs = table.find_all("tr")
        if not trs:
            raise ValueError("Report contains a table without a header.")
        raw_headers = [cell.get_text(" ", strip=True) for cell in trs[0].find_all(["th", "td"])]
        headers = [normalize_header(x) for x in raw_headers]
        if len([x for x in headers if x]) != len(set(x for x in headers if x)):
            raise ValueError("Duplicate normalized headers require review.")
        section = identify(table, headers)
        if section in sections:
            raise ValueError(f"Duplicate section: {section}")
        sections[section] = (raw_headers, len(trs)-1)
        if any(a != b for a, b in zip(raw_headers, headers)):
            issues.append((section, 0, "Header labels normalized for matching; originals retained."))
        for row_num, tr in enumerate(trs[1:], 1):
            cells = [cell.get_text(" ", strip=True) for cell in tr.find_all(["th", "td"])]
            if len(cells) != len(headers):
                raise ValueError(f"{section} row {row_num}: expected {len(headers)} cells, found {len(cells)}")
            raw = dict(zip(raw_headers, cells))
            source = dict(zip(headers, cells))
            segment = "MERCHANT" if section in ("merchant_rules", "top_merchants") else (
                "CONSUMER" if section in ("consumer_rules", "top_consumers") else clean(source.get("customer_segment")))
            if segment:
                segment = segment.upper()
            ids = list(dict.fromkeys(x.upper() for x in RULE_RE.findall(source.get("rul_id", ""))))
            if "rul_id" in source and not ids:
                issues.append((section, row_num, f"Rule identifier unavailable: {source['rul_id']!r}; row retained."))
            row = {"section": section, "source_row": row_num, "segment": segment,
                   "rule_id": ids[0] if len(ids) == 1 else None, "rule_ids": ids,
                   "description": clean(source.get("rul_desc")), "customer_id": clean(source.get("pay_usr_no")),
                   "payer_name": clean(source.get("pay_real_name_mask")), "payee_name": clean(source.get("stl_real_name_mask")),
                   "transaction_type": clean(source.get("transaction_type")), "kyc_level": clean(source.get("kyc_lvl")),
                   "cluster": clean(source.get("user_cluster")), "raw_json": json.dumps(raw, ensure_ascii=False)}
            numeric_fields = {"amount": ("sum" if section.startswith("top_") else "total_ord_amt", False),
                              "trigger_count": ({"merchant_rules": "merchant_trigger_count", "consumer_rules": "consumer_trigger_count",
                                                 "transaction_types": "total_trigger_count"}.get(section, "total_hits"), True),
                              "affected_users": ("affected_users", True), "triggered_rules": ("triggered_rules", True),
                              "days_triggered": ("days_triggered", True), "unique_rules": ("unique_risk_rules", True)}
            for key, (source_key, integer) in numeric_fields.items():
                try:
                    row[key] = number(source.get(source_key), integer)
                except ValueError as exc:
                    row[key] = None
                    issues.append((section, row_num, f"{source_key}: {exc}; no value substituted."))
            for key, source_key in (("transaction_date", "tx_dt"), ("last_triggered", "last_triggered")):
                try:
                    row[key] = reported_date(source.get(source_key))
                except ValueError as exc:
                    row[key] = None
                    issues.append((section, row_num, str(exc)))
            if row.get("last_triggered") and row["last_triggered"] > actual_date.isoformat():
                issues.append((section, row_num, "Dormant last-triggered date is after this report date."))
            if row.get("transaction_date") and row["transaction_date"] != actual_date.isoformat():
                issues.append((section, row_num, "Transaction date differs from the subject report date."))
            rows.append(row)
    missing = set(SECTION_NAMES) - set(sections)
    if missing:
        raise ValueError("Missing report section(s): " + ", ".join(sorted(missing)))
    # Coverage is a separate reported aggregate, not a replacement for detailed rule rows.
    for coverage in (r for r in rows if r["section"] == "coverage"):
        segment = coverage["segment"]
        detailed = {r["rule_id"] for r in rows if r["section"] == f"{segment.lower()}_rules" and r["rule_id"]}
        if coverage["triggered_rules"] != len(detailed):
            issues.append(("coverage", coverage["source_row"],
                           f"{segment}: coverage reports {coverage['triggered_rules']} rules; detail identifies {len(detailed)}. Scopes may differ."))
    active = {r["rule_id"] for r in rows if r["section"] in ("consumer_rules", "merchant_rules")}
    for row in rows:
        if row["section"] == "dormant" and row["rule_id"] in active:
            issues.append(("dormant", row["source_row"], "Rule is listed as both dormant and active in the same report."))
    return sections, rows, issues


def ingest_exports(db, folder, logger=None):
    stats = {"imported": 0, "unchanged": 0, "failed": 0}
    folder = Path(folder)
    for path in ([folder] if folder.is_file() else sorted(folder.glob("*.json"))):
        content = path.read_bytes()
        digest = hashlib.sha256(content).hexdigest()
        identity = hashlib.sha256(str(path.resolve()).encode()).hexdigest()
        existing = db.execute("SELECT content_hash,status FROM reports WHERE id=?", (identity,)).fetchone()
        if existing and existing["content_hash"] == digest and existing["status"] == "Received":
            stats["unchanged"] += 1
            continue
        export, error = {}, None
        try:
            export = json.loads(content)
            sections, rows, issues = parse_report(export)
            status = "Received"
        except (ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
            status, error = "Processing Failed", str(exc)
            sections, rows, issues = {}, [], []
        message = export.get("message", {}) if isinstance(export, dict) else {}
        report_date = export.get("reportDate") if isinstance(export, dict) else None
        if not report_date:
            match = re.search(r"\d{4}-\d{2}-\d{2}", path.stem)
            report_date = match.group() if match else None
        now = datetime.now(EAT).isoformat()
        db.execute("""INSERT INTO reports(id,report_date,received_at,source_path,subject,mailbox,message_id,change_key,content_hash,status,error,processed_at)
                      VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                      report_date=excluded.report_date,received_at=excluded.received_at,subject=excluded.subject,
                      mailbox=excluded.mailbox,message_id=excluded.message_id,change_key=excluded.change_key,
                      content_hash=excluded.content_hash,status=excluded.status,error=excluded.error,processed_at=excluded.processed_at""",
                   (identity, report_date, message.get("receivedDateTime"), str(path.resolve()), message.get("subject"),
                    export.get("mailbox") if isinstance(export, dict) else None, message.get("id"),
                    message.get("changeKey") or message.get("@odata.etag"), digest, status, error, now))
        for table in ("sections", "records", "issues"):
            db.execute(f"DELETE FROM {table} WHERE report_id=?", (identity,))
        for section, (headers, count) in sections.items():
            db.execute("INSERT INTO sections VALUES(?,?,?,?)", (identity, section, count, json.dumps(headers)))
        for row in rows:
            rule_ids = row.pop("rule_ids")
            columns = ["report_id"] + list(row)
            cursor = db.execute(f"INSERT INTO records({','.join(columns)}) VALUES({','.join('?' for _ in columns)})", [identity] + list(row.values()))
            db.executemany("INSERT INTO record_rules VALUES(?,?)", [(cursor.lastrowid, rule) for rule in rule_ids])
        db.executemany("INSERT INTO issues(report_id,section,source_row,detail) VALUES(?,?,?,?)",
                       [(identity, *issue) for issue in issues])
        stats["imported" if status == "Received" else "failed"] += 1
        db.commit()  # A later failure cannot lose earlier successful reports.
        if logger and error:
            logger.error("Report %s: %s", report_date, error)
    return stats


# NEO Master: source rows and parameters remain versioned and auditable.


DEFAULT_MASTER = ROOT / "data" / "neo_master.xlsx"
PARAMETER_RE = re.compile(r"^\s*([a-zA-Z_]\w*)\s*[-–]\s*(GE|GT|LE|LT|EQ|NE|CT|NC|IN)\s*[-–]\s*(.*?)\s*$", re.I)


def category_for(raw):
    """Configuration-derived tags, with a visible basis; these are not observed coverage."""
    text = " ".join(str(v) for k, v in raw.items() if k not in ("Operation no.", "Warning value")).lower()
    tags, basis = [], []
    checks = [
        ("Single amount limit", ("single_mu", "single transaction amount", "single transaction limit")),
        ("Cumulative amount limit", ("amt_count", "cumulative amount", "cumulative value", "cumulative outgoing")),
        ("Frequency / velocity", ("tx_count", "transaction count", "number of transactions", "frequency", "interval", "seconds", "minutes")),
        ("KYC / eligibility", ("kyc", "usr_lvl", "user level", "allowed", "allowable", "eligibility")),
        ("List screening", ("blacklist", "black list", "whitelist", "white list")),
        ("Dormancy / reactivation", ("has not transacted", "dormant", "inactive")),
        ("Behaviour / concentration", ("times greater", "new account", "different merchants", "small amount", "consecutive")),
    ]
    for tag, terms in checks:
        hits = [term for term in terms if term in text]
        if hits:
            tags.append(tag)
            basis.append(f"{tag}: {', '.join(hits)}")
    return "; ".join(tags) or "Unclassified", "; ".join(basis) or "No supported keyword match; needs manual review."


def master_path():
    import os
    configured = os.getenv("NEO_MASTER_PATH")
    if configured:
        return Path(configured).expanduser().resolve()
    return DEFAULT_MASTER if DEFAULT_MASTER.exists() else None


def numeric_token(value):
    value = str(value).replace(",", "").strip()
    return Decimal(value) if re.fullmatch(r"\d+(?:\.\d+)?", value) else None


def import_master(db, path):
    path = Path(path).resolve()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    existing = db.execute("SELECT row_count FROM master_versions WHERE id=?", (digest,)).fetchone()
    if existing:
        db.execute("UPDATE master_versions SET active=(id=?)", (digest,))
        return {"rows": existing["row_count"], "unchanged": True, "version": digest}
    snapshots = ROOT / "data" / "masters"
    snapshots.mkdir(parents=True, exist_ok=True)
    snapshot = snapshots / f"{digest}.xlsx"
    shutil.copyfile(path, snapshot)
    workbook = load_workbook(path, read_only=True, data_only=False)
    db.execute("INSERT INTO master_versions VALUES(?,?,?,?,?,?,0)",
               (digest, path.name, str(path), str(snapshot), datetime.now(EAT).isoformat(), 0))
    operations = defaultdict(list)
    count = 0
    try:
        for sheet in workbook:
            headers = None
            for row_num, cells in enumerate(sheet.iter_rows(values_only=True), 1):
                values = [str(x) if x is not None else "" for x in cells]
                if headers is None:
                    if "Rule ID" in values and "Operation no." in values:
                        headers = values
                    continue
                raw = {key: value for key, value in zip(headers, values) if key}
                rule = clean(raw.get("Rule ID"))
                if not rule or not RULE_RE.fullmatch(rule):
                    continue
                rule = rule.upper()
                op = clean(raw.get("Operation no."))
                category, basis = category_for(raw)
                fields = {
                    "version_id": digest, "sheet": sheet.title, "source_row": row_num,
                    "rule_id": rule, "operation_no": op,
                    "description": clean(raw.get("Rule description") or raw.get("Rule title")),
                    "channel": clean(raw.get("Channel")), "product": clean(raw.get("Payment route or product")),
                    "direction": clean(raw.get("Direction")), "time_window": clean(raw.get("Time window")),
                    "customer_group": clean(raw.get("Customer group")), "check_type": clean(raw.get("Check type (from wording)")),
                    "action": clean(raw.get("Action in workbook") or raw.get("Operation")),
                    "parameter_status": clean(raw.get("Parameter status")), "category": category, "category_basis": basis,
                    "parameters_text": clean(raw.get("Parameter values")), "prompt": clean(raw.get("Admin prompt")),
                    "raw_json": json.dumps(raw, ensure_ascii=False),
                }
                columns = list(fields)
                config_id = db.execute(f"INSERT INTO config_rows({','.join(columns)}) VALUES({','.join('?' for _ in columns)})",
                                       list(fields.values())).lastrowid
                operations[(rule, op)].append((config_id, fields, raw))
                count += 1

                def issue(detail):
                    db.execute("INSERT INTO config_issues(version_id,config_id,rule_id,operation_no,detail) VALUES(?,?,?,?,?)",
                               (digest, config_id, rule, op, detail))

                if fields["parameters_text"]:
                    parsed = []
                    for line_no, line in enumerate(fields["parameters_text"].splitlines(), 1):
                        if not line.strip():
                            continue
                        match = PARAMETER_RE.fullmatch(line)
                        factor, operator, value = match.groups() if match else (None, None, None)
                        db.execute("INSERT INTO config_parameters(config_id,source_line,factor,operator,value,raw_text) VALUES(?,?,?,?,?,?)",
                                   (config_id, line_no, factor, operator, value, line))
                        if match:
                            parsed.append((factor.lower(), operator.upper(), value))
                        else:
                            issue(f"Parameter line {line_no} needs review; original text retained: {line}")
                    metric_parameters = [(factor, operator, value) for factor, operator, value in parsed
                                         if factor in ("single_mu", "amt_count", "tx_count")]
                    for factor, operator, value in metric_parameters:
                        numeric = numeric_token(value)
                        warning = numeric_token(raw.get("Warning value", ""))
                        if numeric is not None and warning is not None and numeric != warning:
                            issue(f"Threshold conflict: parameter {factor} {operator} {value}; Warning value {raw['Warning value']}. Neither selected as authoritative.")
                        prompt = fields["prompt"] or ""
                        candidates = re.findall(r"(?:>|exceed(?:s|ing)?|greater than)\s*(?:KES\.?\s*)?(\d[\d,]*(?:\.\d+)?)", prompt, re.I)
                        for candidate in candidates:
                            stated = numeric_token(candidate)
                            if numeric is not None and stated is not None and numeric != stated:
                                issue(f"Prompt/parameter discrepancy: prompt says {candidate}; parameter {factor} {operator} {value}. Requires owner review.")
                        if factor == "amt_count" and re.search(r"\bcount\b", prompt, re.I):
                            issue("Dimension discrepancy: prompt describes a count while amt_count is documented as an amount factor. No interpretation substituted.")
                    if fields["channel"] == "USSD" and any(f == "bus_cnl" and v == "USD" for f, _, v in parsed):
                        issue("Channel wording is USSD but bus_cnl parameter is USD. Value retained; do not assume equivalence.")
                if sheet.title == "NEO checklist":
                    missing = [name for name in ("channel", "product", "direction", "time_window", "customer_group", "action", "parameters_text") if not fields[name]]
                    if missing:
                        issue("Incomplete configuration fields: " + ", ".join(missing))
                    if not clean(raw.get("Where and when checked")):
                        issue("Production verification provenance is not documented in Where and when checked.")
                if fields["parameter_status"] and "invalid" in fields["parameter_status"].lower():
                    issue("Workbook marks this operation as invalid; inclusion does not establish it is enabled in Production.")
                if any(str(x).startswith("=") for x in raw.values()):
                    issue("Formula text retained without evaluation; review in the source workbook.")
        if count == 0:
            raise ValueError("No rule rows found with Rule ID and Operation no. headers.")
        for (rule, op), items in operations.items():
            sheets = {item[1]["sheet"] for item in items}
            if len(sheets) < 2:
                config_id = items[0][0]
                db.execute("INSERT INTO config_issues(version_id,config_id,rule_id,operation_no,detail) VALUES(?,?,?,?,?)",
                           (digest, config_id, rule, op, "Operation appears in only one workbook sheet; parameter/wording coverage is incomplete."))
            actions = {item[1]["action"] for item in items if item[1]["action"]}
            if len(actions) > 1:
                for config_id, fields, raw in items:
                    db.execute("INSERT INTO config_issues(version_id,config_id,rule_id,operation_no,detail) VALUES(?,?,?,?,?)",
                               (digest, config_id, rule, op, "Configured actions disagree for the same rule/operation across source rows: " + " | ".join(sorted(actions))))
        db.execute("UPDATE master_versions SET active=0")
        db.execute("UPDATE master_versions SET active=1,row_count=? WHERE id=?", (count, digest))
    finally:
        workbook.close()
    return {"rows": count, "unchanged": False, "version": digest}
