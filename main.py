"""Download daily Financial Crime Report emails using Microsoft Graph."""

import argparse
from datetime import date
import os
from pathlib import Path

from dotenv import load_dotenv

from utils.email_output import dump_email, setup_logging
from utils.microsoft_graph_helper import GraphError, MicrosoftGraphClient


ROOT = Path(__file__).resolve().parent


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mailbox", help="Receiving mailbox address or user ID")
    parser.add_argument(
        "--date", type=date.fromisoformat, metavar="YYYY-MM-DD",
        help="Only export this subject date; default: all matching daily reports",
    )
    args = parser.parse_args(argv)
    logger, log_path = setup_logging(ROOT / "logs")
    logger.info("Started email scrape; log: %s", log_path)

    try:
        load_dotenv(ROOT / ".env", override=False, interpolate=False)
        mailbox = (args.mailbox or os.getenv("MICROSOFT_GRAPH_MAILBOX", "")).strip()
        if not mailbox:
            raise ValueError(
                "Set MICROSOFT_GRAPH_MAILBOX in .env or pass --mailbox with a "
                "mailbox that receives the distribution list's emails. "
                "A distribution list is not itself a readable mailbox."
            )
        output_dir = ROOT / "output" / "emails"
        count = 0
        with MicrosoftGraphClient.from_environment(mailbox, logger) as client:
            for message, report_date in client.iter_reports(args.date):
                paths = dump_email(message, report_date, mailbox, output_dir)
                logger.info(
                    "Exported report %s received %s to %s",
                    report_date, message.get("receivedDateTime", "unknown"), paths["text"],
                )
                # The complete readable body is also kept in this run's .log file.
                logger.info(
                    "BEGIN EMAIL BODY [%s]\n%s\nEND EMAIL BODY [%s]",
                    paths["text"].stem, paths["text"].read_text(encoding="utf-8"),
                    paths["text"].stem, extra={"body_dump": True},
                )
                count += 1
        if not count:
            logger.warning("No matching reports found%s.", f" for {args.date}" if args.date else "")
        logger.info("Finished: %d report(s) exported to %s", count, output_dir)
        return 0 if count else 2
    except (ValueError, GraphError, OSError) as exc:
        logger.error("Scrape failed: %s", exc)
        return 1
    except KeyboardInterrupt:
        logger.warning("Scrape interrupted.")
        return 130
    finally:
        for handler in list(logger.handlers):
            handler.close()
            logger.removeHandler(handler)


if __name__ == "__main__":
    raise SystemExit(main())
