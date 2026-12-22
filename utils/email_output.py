"""Timestamped run logs and body exports for later analysis."""

from datetime import datetime, timedelta, timezone
import hashlib
from html.parser import HTMLParser
import json
import logging
from pathlib import Path
import re
import sys


EAT = timezone(timedelta(hours=3), name="Africa/Nairobi")


class NairobiFormatter(logging.Formatter):
    def formatTime(self, record, datefmt=None):
        return datetime.fromtimestamp(record.created, EAT).strftime(datefmt or "%Y-%m-%d %H:%M:%S %Z")


def setup_logging(log_dir):
    log_dir = Path(log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(EAT).strftime("%Y-%m-%d_%I-%M%p")
    for index in range(1, 10000):
        prefix = "financial_crime" if index == 1 else f"financial_crime_{index}"
        log_path = log_dir / f"{prefix}_{timestamp}.log"
        try:
            file_handler = logging.FileHandler(log_path, mode="x", encoding="utf-8")
            break
        except FileExistsError:
            continue
    else:
        raise OSError("Unable to create a unique run log.")
    logger = logging.getLogger(f"financial_crime_scraper.{log_path.stem}")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    formatter = NairobiFormatter("%(asctime)s %(levelname)s %(message)s")
    console = logging.StreamHandler(sys.stderr)
    console.addFilter(lambda record: not getattr(record, "body_dump", False))
    for handler in (file_handler, console):
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    return logger, log_path


class BodyTextParser(HTMLParser):
    """Retain report rows and ignore scripts, styles and document headers."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.ignored = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"head", "script", "style"}:
            self.ignored += 1
        if not self.ignored:
            if tag in {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "table"}:
                self.parts.append("\n")
            elif tag in {"td", "th"}:
                self.parts.append("\t")

    def handle_endtag(self, tag):
        if tag in {"head", "script", "style"}:
            self.ignored = max(0, self.ignored - 1)
        elif not self.ignored and tag in {"p", "div", "tr", "li", "h1", "h2", "h3", "table"}:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.ignored:
            self.parts.append(re.sub(r"\s+", " ", data))

    def text(self):
        lines = [line.strip() for line in "".join(self.parts).replace("\xa0", " ").splitlines()]
        return "\n".join(line for line in lines if line)


def dump_email(message, report_date, mailbox, output_dir):
    body = message.get("body")
    if not isinstance(body, dict) or not isinstance(body.get("content"), str):
        raise ValueError("Matching email has no readable body; verify Mail.Read permission.")
    content = body["content"]
    content_type = body.get("contentType", "").lower()
    if content_type not in {"html", "text"}:
        raise ValueError("Matching email has an unsupported body content type.")
    text = content
    if content_type == "html":
        parser = BodyTextParser()
        parser.feed(content)
        parser.close()
        text = parser.text()
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    identity = f"{mailbox.casefold()}:{message.get('internetMessageId') or message['id']}"
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]
    stem = f"financial_crime_{report_date.isoformat()}_{digest}"
    paths = {"text": output_dir / f"{stem}.txt", "json": output_dir / f"{stem}.json"}
    paths["text"].write_text(text, encoding="utf-8")
    if content_type == "html":
        paths["html"] = output_dir / f"{stem}.html"
        paths["html"].write_text(content, encoding="utf-8")
    paths["json"].write_text(json.dumps({
        "mailbox": mailbox, "reportDate": report_date.isoformat(),
        "exportedAt": datetime.now(EAT).isoformat(), "message": message,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return paths
