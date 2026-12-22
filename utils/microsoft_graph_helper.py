"""Read-only Microsoft Graph access and daily report matching."""

from datetime import date
import logging
import os
import re
from urllib.parse import quote, urlsplit

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


GRAPH_URL = "https://graph.microsoft.com/v1.0"
SENDER = "loopdfsbot@ncbagroup.com"
RECIPIENT = "DigitalBusinessOperationalRiskManagement1@ncbagroup.com"
SUBJECT_PREFIX = "Financial Crime Report Risk Engine Insights"
SUBJECT_PATTERN = re.compile(
    rf"{re.escape(SUBJECT_PREFIX)}\s*[-\u2013\u2014]\s*(\d{{1,2}})\s+([A-Za-z]{{3}})\s+(\d{{4}})",
    re.IGNORECASE,
)
MONTHS = {name: index for index, name in enumerate(
    "jan feb mar apr may jun jul aug sep oct nov dec".split(), start=1
)}


class GraphError(RuntimeError):
    """An authentication, network, or Microsoft Graph API error."""


def matching_report_date(message, requested_date=None):
    """Return the report date only when subject, sender and To address match."""
    sender = (message.get("from") or {}).get("emailAddress", {}).get("address", "")
    recipients = {
        item.get("emailAddress", {}).get("address", "").strip().casefold()
        for item in message.get("toRecipients", [])
    }
    if sender.strip().casefold() != SENDER.casefold() or RECIPIENT.casefold() not in recipients:
        return None
    subject = " ".join((message.get("subject") or "").split())
    match = SUBJECT_PATTERN.fullmatch(subject)
    if not match:
        return None
    day, month, year = match.groups()
    try:
        report_date = date(int(year), MONTHS[month.lower()], int(day))
    except (KeyError, ValueError):
        return None
    return report_date if requested_date is None or report_date == requested_date else None


class MicrosoftGraphClient:
    def __init__(self, tenant_id, client_id, client_secret, mailbox, logger=None):
        self.tenant_id = tenant_id
        self.client_id = client_id
        self.client_secret = client_secret
        self.mailbox = mailbox
        self.logger = logger or logging.getLogger(__name__)
        self.session = requests.Session()
        self.session.mount("https://", HTTPAdapter(max_retries=Retry(
            total=3, backoff_factor=1, status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=frozenset({"GET", "POST"}), raise_on_status=False,
        )))

    @classmethod
    def from_environment(cls, mailbox, logger=None):
        names = ("MICROSOFT_GRAPH_TENANT_ID", "MICROSOFT_GRAPH_CLIENT_ID", "MICROSOFT_GRAPH_CLIENT_SECRET")
        values = [os.getenv(name, "").strip() for name in names]
        missing = [name for name, value in zip(names, values) if not value]
        if missing:
            raise ValueError("Missing .env credentials: " + ", ".join(missing))
        return cls(*values, mailbox, logger)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.session.close()

    def _request(self, method, url, **kwargs):
        try:
            response = self.session.request(method, url, timeout=(10, 60), **kwargs)
        except requests.RequestException as exc:
            # Do not log request objects, headers, tokens, or credential payloads.
            raise GraphError(f"Network request failed ({type(exc).__name__}).") from None
        try:
            data = response.json()
        except ValueError:
            raise GraphError(f"API returned non-JSON data (HTTP {response.status_code}).") from None
        if response.status_code >= 400:
            error = data.get("error", "unknown_error") if isinstance(data, dict) else "unknown_error"
            code = error.get("code", "unknown_error") if isinstance(error, dict) else str(error)
            code = re.sub(r"[^A-Za-z0-9_.-]", "_", code)[:100]
            hint = {
                401: "Check the tenant, client ID and client secret.",
                403: "The app needs Mail.Read application permission, admin consent and access to this mailbox.",
                404: "Check the receiving mailbox address; distribution lists do not have mailboxes.",
                429: "Microsoft Graph is throttling requests; try again later.",
            }.get(response.status_code, "Check the app credentials and Microsoft Graph configuration.")
            raise GraphError(f"HTTP {response.status_code} ({code}). {hint}")
        if not isinstance(data, dict):
            raise GraphError("API returned an unexpected JSON response.")
        return data

    def authenticate(self):
        data = self._request(
            "POST",
            f"https://login.microsoftonline.com/{quote(self.tenant_id, safe='')}/oauth2/v2.0/token",
            data={
                "client_id": self.client_id, "client_secret": self.client_secret,
                "scope": "https://graph.microsoft.com/.default", "grant_type": "client_credentials",
            },
        )
        token = data.get("access_token")
        if not token:
            raise GraphError("Authentication response contained no access token.")
        self.session.headers.update({
            "Authorization": f"Bearer {token}",
            "Prefer": 'outlook.body-content-type="html", IdType="ImmutableId"',
        })
        self.logger.info("Authenticated with Microsoft Graph.")

    def iter_reports(self, requested_date=None, should_download=None):
        """Page through candidates, downloading full bodies only for exact matches."""
        self.authenticate()
        mailbox_url = f"{GRAPH_URL}/users/{quote(self.mailbox, safe='')}/messages"
        url = mailbox_url
        params = {
            "$filter": f"from/emailAddress/address eq '{SENDER}' and startswith(subject,'{SUBJECT_PREFIX}')",
            "$select": "id,subject,from,toRecipients,receivedDateTime,internetMessageId,changeKey",
            "$top": 100,
        }
        seen = set()
        while url:
            # A pagination link must never send the bearer token to a different host.
            parsed = urlsplit(url)
            if parsed.scheme != "https" or parsed.netloc != "graph.microsoft.com":
                raise GraphError("Microsoft Graph returned an invalid pagination URL.")
            page = self._request("GET", url, params=params)
            messages = page.get("value")
            if not isinstance(messages, list):
                raise GraphError("Message listing response contained no message list.")
            for message in messages:
                report_date = matching_report_date(message, requested_date)
                if report_date is None or message["id"] in seen:
                    continue
                seen.add(message["id"])
                if should_download is not None and not should_download(message, report_date):
                    continue
                full_message = self._request(
                    "GET", f"{mailbox_url}/{quote(message['id'], safe='')}",
                    params={"$select": "id,subject,from,toRecipients,ccRecipients,receivedDateTime,internetMessageId,changeKey,body"},
                )
                if matching_report_date(full_message, requested_date) == report_date:
                    yield full_message, report_date
            self.logger.info("Scanned a page of %d candidate message(s).", len(messages))
            url = page.get("@odata.nextLink")
            params = None  # nextLink already contains the complete query.
