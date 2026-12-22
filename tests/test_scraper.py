"""Five focused checks for scraping, source exports and ingestion recovery."""
from datetime import date, datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock
from utils.email_output import EAT, dump_email, setup_logging
from utils.ingestion import ingest_exports
from utils.microsoft_graph_helper import (
    GraphError, MicrosoftGraphClient, RECIPIENT, SENDER, matching_report_date,
)
from utils.storage import connect, reporting_calendar


def report(subject="Financial Crime Report Risk Engine Insights – 17 Dec 2026"):
    return {
        "id": "message/one", "internetMessageId": "<report@example.com>",
        "subject": subject, "from": {"emailAddress": {"address": SENDER}},
        "toRecipients": [{"emailAddress": {"address": RECIPIENT}}],
        "receivedDateTime": "2026-12-18T07:00:00Z",
        "body": {"contentType": "html", "content": (
            "<html><head><style>hidden</style></head><body><p>Risk &amp; insights</p>"
            "<table><tr><th>Type</th><th>Count</th></tr><tr><td>Fraud</td><td>7</td></tr>"
            "</table><p>Review €100</p></body></html>"
        )},
    }


class ScraperTests(unittest.TestCase):
    def test_daily_matching_and_false_positives(self):
        for subject, expected in [
            ("Financial Crime Report Risk Engine Insights – 17 Dec 2026", date(2026, 12, 17)),
            ("Financial Crime Report Risk Engine Insights - 1 Jan 2027", date(2027, 1, 1)),
            ("Financial Crime Report Risk Engine Insights — 31 Feb 2026", None),
            ("RE: Financial Crime Report Risk Engine Insights – 17 Dec 2026", None),
        ]:
            with self.subTest(subject=subject):
                self.assertEqual(matching_report_date(report(subject)), expected)
        self.assertIsNone(matching_report_date(report(), date(2026, 12, 18)))
        message = report()
        message["from"]["emailAddress"]["address"] = "someone@ncbagroup.com"
        self.assertIsNone(matching_report_date(message))
        message = report()
        message["toRecipients"][0]["emailAddress"]["address"] = "other@ncbagroup.com"
        self.assertIsNone(matching_report_date(message))

    def test_pagination_fetches_bodies_only_for_matches(self):
        unrelated = report("Unrelated subject")
        next_url = "https://graph.microsoft.com/v1.0/users/mail/messages?$skip=100"
        with MicrosoftGraphClient("tenant", "client", "secret", "reader@ncbagroup.com") as client:
            client.authenticate = Mock()
            client._request = Mock(side_effect=[
                {"value": [unrelated], "@odata.nextLink": next_url},
                {"value": [report()]}, report(),
            ])
            self.assertEqual(list(client.iter_reports()), [(report(), date(2026, 12, 17))])
            calls = client._request.call_args_list
            self.assertEqual(calls[1].args, ("GET", next_url))
            self.assertIsNone(calls[1].kwargs["params"])
            self.assertTrue(calls[2].args[1].endswith("/message%2Fone"))
            client._request = Mock(return_value={"value": [], "@odata.nextLink": "https://other.example/messages"})
            with self.assertRaises(GraphError):
                list(client.iter_reports())

    def test_body_exports_and_unique_timestamped_logs(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder)
            paths = dump_email(report(), date(2026, 12, 17), "reader@ncbagroup.com", output)
            text = paths["text"].read_text(encoding="utf-8")
            self.assertIn("Risk & insights", text)
            self.assertIn("Fraud\t7", text)
            self.assertIn("€100", text)
            self.assertNotIn("hidden", text)
            self.assertEqual(paths["html"].read_text(encoding="utf-8"), report()["body"]["content"])
            self.assertEqual(json.loads(paths["json"].read_text(encoding="utf-8"))["reportDate"], "2026-12-17")
            self.assertEqual(paths, dump_email(report(), date(2026, 12, 17), "reader@ncbagroup.com", output))
            log_paths = []
            for _ in range(2):
                logger, log_path = setup_logging(output / "logs")
                logger.info("Body: %s", text, extra={"body_dump": True})
                for handler in list(logger.handlers):
                    handler.close()
                    logger.removeHandler(handler)
                self.assertRegex(log_path.name, r"financial_crime(?:_2)?_\d{4}-\d{2}-\d{2}_\d{2}-\d{2}(AM|PM)\.log")
                self.assertIn("Fraud\t7", log_path.read_text(encoding="utf-8"))
                log_paths.append(log_path)
            self.assertNotEqual(*log_paths)


def email_export(day="2026-12-17"):
    schemas = [
        ("Users with consecutive triggers (14-day)", ["pay_usr_no", "days_triggered"]),
        ("Coverage by customer type", ["customer_segment", "affected_users", "triggered_rules"]),
        ("Risk Rules Hit by MERCHANTS", ["rul_id", "merchant_trigger_count", "total_ord_amt"]),
        ("Risk Rules Hit by CONSUMERS", ["rul_id", "consumer_trigger_count", "total_ord_amt"]),
        ("Top 10 High-Risk Consumers", ["pay_usr_no", "total_hits", "user_cluster"]),
        ("Top 10 High-Risk Merchants", ["pay_usr_no", "total_hits", "user_cluster"]),
        ("Top 20 Triggered Risk Rules by Type and Segment", ["transaction_type", "total_trigger_count"]),
        ("Dormant risk rules (30+ days)", ["rul_id", "last_triggered"]),
    ]
    # Reproduce Outlook headings fragmented across inline elements and NBSPs.
    body = "".join("<table><caption>" + "".join(f"<span>{word}</span>&nbsp;" for word in title.split()) + "</caption><tr>"
                   + "".join(f"<th>{header}</th>" for header in headers) + "</tr></table>" for title, headers in schemas)
    date_value = date.fromisoformat(day)
    return {"reportDate": day, "mailbox": "reader@ncbagroup.com", "message": {
        "id": "test", "subject": f"Financial Crime Report Risk Engine Insights – {date_value.day} Dec {date_value.year}",
        "receivedDateTime": "2026-12-18T06:30:00Z", "body": {"contentType": "html", "content": body},
        "from": {"emailAddress": {"address": "loopdfsbot@ncbagroup.com"}},
        "toRecipients": [{"emailAddress": {"address": "DigitalBusinessOperationalRiskManagement1@ncbagroup.com"}}],
    }}


class PipelineTests(unittest.TestCase):
    def test_idempotency_failure_and_recovery(self):
        with tempfile.TemporaryDirectory() as folder, connect(Path(folder) / "test.db") as db:
            path = Path(folder) / "financial_crime_2026-12-17_example.json"
            original = email_export()
            path.write_text(json.dumps(original), encoding="utf-8")
            self.assertEqual(ingest_exports(db, path)["imported"], 1)
            self.assertEqual(ingest_exports(db, path)["unchanged"], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM reports").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM sections").fetchone()[0], 8)
            broken = email_export()
            broken["message"]["body"]["content"] = "<p>Malformed report without tables</p>"
            path.write_text(json.dumps(broken), encoding="utf-8")
            self.assertEqual(ingest_exports(db, path)["failed"], 1)
            self.assertEqual(db.execute("SELECT status FROM current_reports").fetchone()[0], "Processing Failed")
            path.write_text(json.dumps(original), encoding="utf-8")
            self.assertEqual(ingest_exports(db, path)["imported"], 1)
            self.assertEqual(db.execute("SELECT status FROM current_reports").fetchone()[0], "Received")
            self.assertEqual(db.execute("SELECT count(*) FROM sections").fetchone()[0], 8)

    def test_daily_calendar_includes_weekends_and_pending_deadline(self):
        with tempfile.TemporaryDirectory() as folder, connect(Path(folder) / "test.db") as db:
            db.execute("INSERT INTO reports(id,report_date,status) VALUES('a','2026-12-17','Received')")
            db.execute("INSERT INTO reports(id,report_date,status) VALUES('b','2026-12-18','Processing Failed')")
            calendar = reporting_calendar(db, datetime(2026, 12, 20, 15, tzinfo=EAT))
            states = {r["report_date"]: r["status"] for r in calendar}
            self.assertEqual(states, {"2026-12-17": "Received", "2026-12-18": "Processing Failed", "2026-12-19": "Missing", "2026-12-20": "Pending"})
            self.assertNotIn("trigger_count", calendar[2])
            late = email_export("2026-12-19")
            late["message"]["receivedDateTime"] = "2026-12-20T12:00:00Z"
            path = Path(folder) / "financial_crime_2026-12-19_late.json"
            path.write_text(json.dumps(late), encoding="utf-8")
            self.assertEqual(ingest_exports(db, path)["imported"], 1)
            self.assertEqual(ingest_exports(db, path)["unchanged"], 1)
            refreshed = {r["report_date"]: r["status"] for r in reporting_calendar(db, datetime(2026, 12, 20, 15, tzinfo=EAT))}
            self.assertEqual(refreshed["2026-12-19"], "Received")


if __name__ == "__main__":
    unittest.main()
