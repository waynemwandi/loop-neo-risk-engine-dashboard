"""Two-page LOOP risk monitor. All metrics use the original rule-summary sections."""
from datetime import date, timedelta
import json
from pathlib import Path

import altair as alt
from dotenv import load_dotenv
import pandas as pd
import streamlit as st

from refresh import start_refresh, run_refresh, schedule_status
from utils.ingestion import SECTION_NAMES
from utils.storage import ROOT, connect, reporting_calendar

ORANGE, YELLOW, BLACK, GREY = "#F26524", "#EAA440", "#141A21", "#3D4956"
ACTIVE = ["consumer_rules", "merchant_rules"]
load_dotenv(ROOT / ".env", override=False, interpolate=False)
st.set_page_config(page_title="Financial Crime Risk Monitor", layout="wide", initial_sidebar_state="collapsed")
st.html(f"""<style>
 .stApp {{background:#f7f8fa;color:{BLACK}}}
 .block-container {{max-width:1540px;padding:1.25rem 2.5rem 2rem}}
 h1 {{font-size:1.7rem!important;font-weight:650!important;letter-spacing:-.035em}}
 h2,h3 {{font-size:1.05rem!important;font-weight:600!important}}
 [data-testid=stCaptionContainer] {{color:{GREY}}}
 [data-testid=stToolbar] {{display:none}}
 div[class*="st-key-kpi_"] button {{background:white!important;border:0!important;border-bottom:3px solid {ORANGE}!important;border-radius:5px!important;height:98px;text-align:left;justify-content:flex-start;padding:14px 18px;color:{GREY}!important}}
 div[class*="st-key-kpi_"] button strong {{font-size:1.8rem;font-weight:650;color:{BLACK}}}
 [data-testid=stDataFrame] {{border-color:#e8ebee}}
 </style>""")


def snapshot():
    with connect() as db:
        queries = {
            "reports": "SELECT * FROM current_reports ORDER BY report_date",
            "rows": "SELECT a.*, (SELECT group_concat(rule_id, ',') FROM record_rules WHERE record_id=a.id) linked_rules FROM activity_records a",
            "configs": "SELECT c.* FROM config_rows c JOIN master_versions v ON c.version_id=v.id WHERE v.active=1",
            "parameters": "SELECT p.* FROM config_parameters p JOIN config_rows c ON c.id=p.config_id JOIN master_versions v ON c.version_id=v.id WHERE v.active=1",
            "config_issues": "SELECT i.* FROM config_issues i JOIN master_versions v ON i.version_id=v.id WHERE v.active=1",
            "issues": "SELECT i.*,r.report_date FROM issues i JOIN current_reports r ON i.report_id=r.id",
            "history": "SELECT * FROM refresh_runs ORDER BY id DESC",
        }
        data = {name: pd.read_sql_query(sql, db) for name, sql in queries.items()}
        data["calendar"] = pd.DataFrame(reporting_calendar(db))
    return data


def join_values(values):
    return "; ".join(dict.fromkeys(str(x) for x in values.dropna() if str(x).strip())) or None


def rule_index(rows, configs):
    descriptions = pd.concat([rows[["rule_id", "description"]], configs[["rule_id", "description"]]])
    index = descriptions.dropna(subset=["rule_id"]).groupby("rule_id").description.first().to_frame()
    active = rows[rows.section.isin(ACTIVE)]
    stats = active.groupby("rule_id").agg(hits=("trigger_count", lambda x: x.sum(min_count=1)),
        amount=("amount", lambda x: x.sum(min_count=1)), last_active=("report_date", "max"))
    documented = configs.groupby("rule_id")[["channel", "product"]].agg(join_values)
    return index.join(stats).join(documented).reset_index().sort_values("hits", ascending=False, na_position="last")


def navigate(scope="Triggered", rule=None):
    st.session_state.page = "Rule Explorer"
    st.session_state.rule_scope = scope
    if rule:
        st.session_state.selected_rule = rule


def rule_table(frame, key, height=300, scope="All"):
    frame = frame.reset_index(drop=True)
    def select():
        selection = st.session_state[key]["selection"]["rows"]
        if selection:
            navigate(scope, frame.iloc[selection[0]].rule_id)
    st.dataframe(frame, hide_index=True, width="stretch", height=height, key=key,
                 on_select=select, selection_mode="single-row", column_config={
                     "rule_id": "Rule ID", "description": st.column_config.TextColumn("Description", width="large"),
                     "hits": st.column_config.NumberColumn("Hits", format="localized"),
                     "amount": st.column_config.NumberColumn("Reported amount", format="localized"),
                     "last_active": "Last active report", "last_triggered": "Last reported trigger",
                     "channel": "Configured channel", "product": "Configured product"})


def trend(rows, calendar, field="trigger_count"):
    days = pd.MultiIndex.from_product([calendar.report_date, ["CONSUMER", "MERCHANT"]], names=["report_date", "segment"]).to_frame(index=False)
    values = rows.groupby(["report_date", "segment"], as_index=False)[field].sum(min_count=1)
    days = days.merge(values, how="left").sort_values(["segment", "report_date"])
    days["report_date"] = pd.to_datetime(days.report_date)
    days["path"] = days.groupby("segment")[field].transform(lambda x: x.isna().cumsum()).astype(str) + days.segment
    chart = alt.Chart(days).encode(
        x=alt.X("report_date:T", title=None), y=alt.Y(f"{field}:Q", title="Reported hits" if field == "trigger_count" else "Reported amount", axis=alt.Axis(format="~s")),
        color=alt.Color("segment:N", scale=alt.Scale(domain=["CONSUMER", "MERCHANT"], range=[ORANGE, YELLOW]), legend=alt.Legend(title=None, orient="top")),
        detail="path:N", tooltip=[alt.Tooltip("report_date:T", title="Report date"), alt.Tooltip("segment:N", title="Segment"), alt.Tooltip(f"{field}:Q", format=",")])
    plot = (chart.mark_line(strokeWidth=2.2) + chart.mark_point(size=22)).properties(height=240).interactive()
    st.altair_chart(plot.configure_axis(labelColor=GREY, titleColor=GREY, gridColor="#e8ebee").configure_view(stroke=None).configure_legend(labelColor=GREY), theme=None, width="stretch")


def export(frame, key):
    st.download_button("Download CSV", frame.to_csv(index=False).encode("utf-8-sig"), f"{key}.csv", "text/csv", key=f"download_{key}")


def evidence(rows, data, key):
    if rows.empty:
        st.caption("No reported records for this selection.")
        return
    frame = rows.sort_values(["report_date", "section", "source_row"], ascending=[False, True, True]).reset_index(drop=True)
    columns = [c for c in ["report_date", "segment", "rule_id", "customer_id", "payer_name", "trigger_count", "amount", "transaction_type", "last_triggered", "days_triggered", "kyc_level", "cluster", "section", "source_row"] if frame[c].notna().any()]
    event = st.dataframe(frame[columns], hide_index=True, width="stretch", height=280, on_select="rerun", selection_mode="single-row", key=key)
    export(frame, key)
    if event.selection.rows:
        row = frame.iloc[event.selection.rows[0]]
        report = data["reports"].set_index("id").loc[row.report_id]
        st.caption(f"{row.report_date} · {SECTION_NAMES[row.section]} · row {row.source_row} · received {report.received_at}")
        st.json(json.loads(row.raw_json), expanded=False)
        path = Path(report.source_path)
        for col, ext in zip(st.columns(3), ["json", "html", "txt"]):
            source = path.with_suffix(f".{ext}")
            if source.is_file():
                col.download_button(f"Source {ext.upper()}", source.read_bytes(), source.name, key=f"{key}_{ext}")


def compact(value):
    if pd.isna(value):
        return "—"
    for scale, suffix in [(1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")]:
        if abs(value) >= scale:
            return f"{value/scale:,.2f}{suffix}"
    return f"{value:,.0f}"


def overview(rows, calendar, catalog, data):
    active = rows[rows.section.isin(ACTIVE)]
    latest = rows.report_date.max() if not rows.empty else None
    dormant = rows[(rows.section == "dormant") & (rows.report_date == latest)]
    available = (calendar.status == "Received").any()
    kpis = [("Total rule hits", active.trigger_count.sum(min_count=1), "Triggered", "Consumer/Merchant rule summaries only; not unique transactions."),
            ("Rules triggered", active.rule_id.nunique() if available else None, "Triggered", "Distinct IDs in rule detail. Coverage aggregates can have a different scope."),
            ("Reported amount", active.amount.sum(min_count=1), "Triggered", "Rule-associated amounts may overlap. Currency is not stated; this is not unique transaction value."),
            ("Dormant rules", dormant.rule_id.nunique() if latest else None, "Dormant", "Latest report snapshot. Dormant rules have no segment attribution.")]
    for col, (label, value, scope, help_text) in zip(st.columns(4), kpis):
        col.button(f"**{compact(value)}**  \n{label}", key=f"kpi_{label}", help=help_text, width="stretch", on_click=navigate, args=(scope,))
    st.subheader("Rule activity over time")
    if available:
        trend(active, calendar)
    else:
        st.caption("No processed reports in this period. Activity is unavailable.")
    left, right = st.columns([2, 1])
    with left:
        st.subheader("Most triggered rules")
        rule_table(catalog[catalog.rule_id.isin(active.rule_id)][["rule_id", "description", "hits", "amount"]].head(10), "ranked_rules", scope="Triggered")
    with right:
        st.subheader("Dormant rules")
        if latest:
            st.caption(f"Snapshot · {latest}")
        rule_table(dormant[["rule_id", "description", "last_triggered"]].dropna(subset=["rule_id"]).drop_duplicates("rule_id"), "dormant_rules", 268, scope="Dormant")
    with st.expander("Supporting records"):
        section = st.selectbox("Report section", list(SECTION_NAMES), format_func=SECTION_NAMES.get)
        evidence(rows[rows.section == section], data, "overview_evidence")
    completeness(data)


def completeness(data):
    calendar, history = data["calendar"], data["history"]
    counts = calendar.status.value_counts()
    label = " · ".join(f"{counts.get(s, 0)} {s.lower()}" for s in ["Received", "Missing", "Processing Failed", "Pending"])
    with st.expander(f"Reporting completeness · {label}"):
        tabs = st.tabs(["Calendar", "Refresh history", "Data quality"])
        with tabs[0]:
            st.dataframe(calendar[["report_date", "status", "received_at", "error"]], hide_index=True, width="stretch", height=240)
            export(calendar, "calendar")
        with tabs[1]:
            st.caption(schedule_status()["message"])
            st.dataframe(history[["started_at", "finished_at", "kind", "status", "fetched", "imported", "unchanged", "failed", "error"]], hide_index=True, width="stretch", height=210)
            if not history.empty:
                run = st.selectbox("Run log", history.id, format_func=lambda i: f"Run {i}")
                path = Path(history.set_index("id").loc[run].log_path)
                if path.is_file():
                    st.download_button("Download log", path.read_bytes(), path.name)
        with tabs[2]:
            st.dataframe(data["issues"][["report_date", "section", "source_row", "detail"]], hide_index=True, width="stretch", height=220)
            st.caption("Daily calendar, including weekends. Delivery deadline: next day 14:00 Nairobi by default. Gaps are unavailable, never zero. Details: docs/data-notes.md.")


def configuration(rule, data):
    configs = data["configs"][data["configs"].rule_id == rule]
    if configs.empty:
        st.caption("No configuration documented in this Master.")
    else:
        operations = configs.groupby("operation_no", dropna=False)[["channel", "product", "direction", "customer_group", "parameters_text", "action", "parameter_status"]].agg(join_values).reset_index()
        st.dataframe(operations, hide_index=True, width="stretch", height=250, column_config={
            "operation_no": "Operation", "channel": "Channel", "product": "Product / route", "direction": "Direction", "customer_group": "Customer group", "parameters_text": "Thresholds / conditions", "action": "Configured action", "parameter_status": "Workbook status"})
        findings = data["config_issues"][data["config_issues"].rule_id == rule]
        with st.expander(f"Configuration review · {len(findings)} findings"):
            st.dataframe(findings[["operation_no", "detail"]].drop_duplicates(), hide_index=True, width="stretch")
        with st.expander("Full configuration and source fields"):
            st.dataframe(configs[["sheet", "source_row", "operation_no", "category", "category_basis", "prompt"]], hide_index=True, width="stretch")
            index = st.selectbox("Source row", configs.index, format_func=lambda i: f"{configs.loc[i, 'sheet']} · row {configs.loc[i, 'source_row']} · operation {configs.loc[i, 'operation_no']}")
            st.json(json.loads(configs.loc[index, "raw_json"]))
            params = data["parameters"][data["parameters"].config_id.isin(configs.id)]
            st.dataframe(params[["config_id", "factor", "operator", "value", "raw_text"]], hide_index=True, width="stretch")
            export(configs, "configuration")
    with st.expander("Update NEO Master"):
        upload = st.file_uploader("Master workbook", type=["xlsx"])
        if upload and st.button("Import workbook"):
            folder = ROOT / "data" / "incoming"
            folder.mkdir(exist_ok=True, parents=True)
            path = folder / Path(upload.name).name
            path.write_bytes(upload.getvalue())
            result = run_refresh(local_only=True, master=path)
            st.toast("Master imported" if result["status"] == "Succeeded" else result["error"])


def explorer(rows, calendar, catalog, data):
    scope = st.segmented_control("Rule set", ["All", "Triggered", "Dormant"], key="rule_scope")
    route = st.selectbox("Configured channel / product", ["All"] + sorted(set(data["configs"].channel.dropna()) | set(data["configs"]["product"].dropna())), help="Filters documented rules, not the channels of reported transactions.")
    selected = catalog.copy()
    if scope == "Triggered":
        selected = selected[selected.rule_id.isin(rows[rows.section.isin(ACTIVE)].rule_id)]
    elif scope == "Dormant":
        latest = rows.report_date.max()
        selected = selected[selected.rule_id.isin(rows[(rows.section == "dormant") & (rows.report_date == latest)].rule_id)]
    if route != "All":
        cfg = data["configs"]
        selected = selected[selected.rule_id.isin(cfg[(cfg.channel == route) | (cfg["product"] == route)].rule_id)]
    rule_table(selected, "explorer_rules", 240, scope=scope)
    if selected.empty:
        st.caption("No rules match these filters.")
        return
    rule = st.session_state.get("selected_rule")
    if rule not in set(selected.rule_id):
        rule = selected.iloc[0].rule_id
    st.subheader(f"{rule} · {selected.set_index('rule_id').loc[rule].description or ''}")
    linked = rows.linked_rules.fillna("").str.split(",").apply(lambda ids: rule in ids)
    records = rows[(rows.rule_id == rule) | linked]
    tabs = st.tabs(["Configuration", "Activity", "Evidence"])
    with tabs[0]:
        configuration(rule, data)
    with tabs[1]:
        field = st.segmented_control("Measure", ["Hits", "Reported amount"], default="Hits")
        trend(records[records.section.isin(ACTIVE)], calendar, "trigger_count" if field == "Hits" else "amount")
        st.dataframe(records[records.section.isin(ACTIVE)][["report_date", "segment", "trigger_count", "amount"]].sort_values("report_date", ascending=False), hide_index=True, width="stretch", height=200)
    with tabs[2]:
        available = [s for s in SECTION_NAMES if s in set(records.section)]
        if available:
            section = st.selectbox("Evidence section", available, format_func=SECTION_NAMES.get)
            evidence(records[records.section == section], data, "rule_evidence")
        else:
            st.caption("No rule-linked observations in this period.")


@st.fragment(run_every="60s")
def app():
    data = snapshot()
    st.session_state.setdefault("page", "Overview")
    st.session_state.setdefault("rule_scope", "All")
    head, refresh = st.columns([8, 1])
    head.title("Financial Crime Risk Monitor")
    if refresh.button("Refresh", type="primary", width="stretch"):
        start_refresh()
        st.toast("Refresh started")
    received = data["reports"][data["reports"].status == "Received"]
    history = data["history"]
    successful = history[(history.status == "Succeeded") & (history.kind != "Local import")]
    last = successful.iloc[0].finished_at[:16].replace("T", " ") if not successful.empty else "Not yet refreshed"
    latest = received.report_date.max() if not received.empty else "Unavailable"
    counts = data["calendar"].status.value_counts()
    health = f"{counts.get('Missing',0)} missing · {counts.get('Processing Failed',0)} failed"
    if not history.empty and history.iloc[0].status in ["Running", "Failed"]:
        health += f" · Refresh {history.iloc[0].status.lower()}"
    st.caption(f"Latest report {latest}  |  Last successful refresh {last} Nairobi  |  {health}")
    st.segmented_control("Page", ["Overview", "Rule Explorer"], key="page", label_visibility="collapsed")
    first = date.fromisoformat(data["calendar"].report_date.min())
    end = date.fromisoformat(latest) if latest != "Unavailable" else date.today()
    a, b, c = st.columns([2, 1, 2])
    period = a.date_input("Reporting period", (max(first, end-timedelta(days=29)), end), min_value=first, max_value=max(date.today(), end), key="period")
    segment = b.selectbox("Customer segment", ["All", "Consumer", "Merchant"], key="segment")
    search = c.text_input("Rule ID or description", key="search")
    if len(period) != 2:
        return
    rows = data["rows"][data["rows"].report_date.between(*(d.isoformat() for d in period))]
    if segment != "All":
        rows = rows[(rows.segment == segment.upper()) | rows.segment.isna()]
    calendar = data["calendar"][data["calendar"].report_date.between(*(d.isoformat() for d in period))]
    catalog = rule_index(rows, data["configs"])
    if search:
        catalog = catalog[catalog[["rule_id", "description"]].fillna("").agg(" ".join, axis=1).str.contains(search, case=False, regex=False)]
        rows = rows[rows.rule_id.isin(catalog.rule_id) | rows.linked_rules.fillna("").str.split(",").apply(lambda ids: bool(set(ids) & set(catalog.rule_id)))]
    (overview if st.session_state.page == "Overview" else explorer)(rows, calendar, catalog, data)


app()
