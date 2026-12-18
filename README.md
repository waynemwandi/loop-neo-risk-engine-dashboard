# Financial Crime Report email scraper

Read daily risk reports through Microsoft Graph and export their complete email
bodies for analysis. Uses the app credentials in the project-root `.env`.

Matches all three criteria:

- From: `loopdfsbot@ncbagroup.com`
- To: `DigitalBusinessOperationalRiskManagement1@ncbagroup.com`
- Subject: `Financial Crime Report Risk Engine Insights – 17 Dec 2026`, with any
  valid daily date. Hyphens, en dashes, em dashes, and single-digit days are accepted.

Replies, forwards, other senders, and other recipients are excluded. Dates come
from the subject, so a delayed report is still identified by its report date.

## Setup (Git Bash, Python 3.10+)

```bash
python -m venv .venv
source .venv/Scripts/activate
python -m pip install -r requirements.txt
```

Keep the existing credentials in `.env` and add the receiving mailbox:

```dotenv
MICROSOFT_GRAPH_TENANT_ID=your-tenant-id
MICROSOFT_GRAPH_CLIENT_ID=your-app-client-id
MICROSOFT_GRAPH_CLIENT_SECRET=your-client-secret
MICROSOFT_GRAPH_MAILBOX=receiving-mailbox@ncbagroup.com
```

Use a real user/shared mailbox that receives messages sent to the distribution
list. A distribution list has no inbox of its own. If the supplied recipient
address actually belongs to a shared mailbox, it can be used as the mailbox.
The mailbox must retain the distribution list in the message's To recipients.

The Entra application needs **Microsoft Graph → Application permissions →
Mail.Read**, tenant administrator consent, and access to the selected Exchange
Online mailbox. `Mail.ReadBasic.All` cannot read message bodies. The scraper uses
client credentials; it does not sign in a user or use `/me`. See Microsoft's
[app authentication documentation](https://learn.microsoft.com/en-us/graph/auth-v2-service)
and [Mail.Read permission reference](https://learn.microsoft.com/en-us/graph/permissions-reference#mailread).

## Run

```bash
# All matching daily reports, including historical dates.
python main.py

# Export only the report dated 17 December, regardless of delivery date.
python main.py --date 2026-12-17

# Override the mailbox without changing .env.
python main.py --mailbox receiving-mailbox@ncbagroup.com --date 2026-12-17
```

`.env` is loaded relative to `main.py`; existing environment variables take
precedence. The program makes one scrape per invocation. Run it daily with an
external scheduler if needed. Without `--date`, it finds all matching reports
without requiring daily edits. Repeated runs overwrite the same message's export
files using a stable ID; each run creates a new log.

## Output

Each run creates a UTF-8 log using Nairobi time (UTC+3), for example:

```text
logs/financial_crime_2026-12-18_10-00AM.log
```

The log includes progress, errors, and the **complete readable email body**
between `BEGIN EMAIL BODY` / `END EMAIL BODY` markers. Console output contains
progress and errors. Runs started in the same minute get a numbered log prefix.

Matching emails are also saved under `output/emails/`:

```text
financial_crime_2026-12-17_<message-hash>.txt
financial_crime_2026-12-17_<message-hash>.html
financial_crime_2026-12-17_<message-hash>.json
```

- `.txt`: readable body, keeping table cells separated by tabs.
- `.html`: original HTML body, when the email contains HTML.
- `.json`: Graph message including its complete body, sender, recipients,
  received timestamp, message ID, report date, and export timestamp.

Only metadata is paged initially; full bodies are fetched for exact matches.
Queries cover all mailbox folders, including Deleted Items. Requests have
timeouts and up to three retries for throttling/transient failures. All mail
operations are read-only: messages are not moved, deleted, or marked read. See
[Microsoft's message API](https://learn.microsoft.com/en-us/graph/api/user-list-messages?view=graph-rest-1.0).

Credentials and access tokens are never logged. `.env`, logs, body exports,
Python caches, and the local virtual environment are excluded from Git.

Exit codes: `0` = reports exported, `1` = configuration/API/export failure,
`2` = no matching reports, `130` = interrupted.

## Focused verification

```bash
python -m unittest discover -s tests -v
```

The small offline suite covers date/sender/recipient matching, paginated Graph
retrieval, body exports, and timestamped logs. It never uses real credentials.
