from datetime import date
import json
import logging
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from utils.email_output import dump_email, setup_logging
from utils.microsoft_graph_helper import (
    GraphError, MicrosoftGraphClient, RECIPIENT, SENDER, matching_report_date,
)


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


if __name__ == "__main__":
    unittest.main()
