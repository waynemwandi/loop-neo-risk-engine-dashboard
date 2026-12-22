"""Retrieve emails with the existing Graph client, then update the local database."""
import argparse
from contextlib import contextmanager
from datetime import datetime
import os
from pathlib import Path
import shutil
import subprocess
import sys
import csv
import io
import tempfile
from xml.sax.saxutils import escape

from dotenv import load_dotenv

from utils.email_output import EAT, dump_email, setup_logging
from utils.microsoft_graph_helper import MicrosoftGraphClient
from utils.ingestion import DEFAULT_MASTER, import_master, master_path, ingest_exports
from utils.storage import ROOT, connect


@contextmanager
def refresh_lock():
    """An OS-owned lock releases on a crash, preventing concurrent refresh writers."""
    path = ROOT / "data" / "refresh.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    if path.stat().st_size == 0:
        handle.write(b"0")
        handle.flush()
    handle.seek(0)
    locked = False
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        locked = True
    except OSError:
        pass
    try:
        yield locked
    finally:
        if locked:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def run_refresh(local_only=False, master=None, scheduled=False):
    load_dotenv(ROOT / ".env", override=False, interpolate=False)
    logger, log_path = setup_logging(ROOT / "logs")
    stats = {"fetched": 0, "imported": 0, "unchanged": 0, "failed": 0}
    errors = []
    try:
        with refresh_lock() as locked:
            if not locked:
                logger.info("Refresh skipped: another refresh is running.")
                return {"status": "Skipped", **stats, "error": "Another refresh is already running."}
            with connect() as db:
                now = datetime.now(EAT).isoformat()
                db.execute("UPDATE refresh_runs SET status='Failed',finished_at=?,error='Previous process stopped before completion; this run is retrying.' WHERE status='Running'", (now,))
                run_id = db.execute("INSERT INTO refresh_runs(started_at,kind,status,log_path) VALUES(?,?,?,?)",
                                    (now, "Local import" if local_only else ("Scheduled mailbox refresh" if scheduled else "Manual mailbox refresh"),
                                     "Running", str(log_path))).lastrowid
                db.commit()
                logger.info("Refresh %s started (%s).", run_id, "local" if local_only else "mailbox")
                try:
                    imported = ingest_exports(db, ROOT / "output" / "emails", logger)
                    stats.update(imported)
                except Exception as exc:
                    db.rollback()
                    errors.append(f"Local ingestion failed: {type(exc).__name__}: {exc}")
                selected_master = Path(master).resolve() if master else master_path()
                if selected_master:
                    try:
                        result = import_master(db, selected_master)
                        db.commit()
                        if selected_master != DEFAULT_MASTER:
                            shutil.copyfile(selected_master, DEFAULT_MASTER)
                        logger.info("NEO Master: %s source rows, unchanged=%s", result["rows"], result["unchanged"])
                    except Exception as exc:
                        db.rollback()
                        errors.append(f"Master import failed: {type(exc).__name__}: {exc}")
                if not local_only:
                    try:
                        mailbox = os.getenv("MICROSOFT_GRAPH_MAILBOX", "").strip()
                        if not mailbox:
                            raise ValueError("MICROSOFT_GRAPH_MAILBOX is missing from .env.")
                        known = {r["message_id"]: (r["change_key"], r["source_path"]) for r in db.execute(
                            "SELECT message_id,change_key,source_path FROM reports WHERE status='Received' AND lower(mailbox)=lower(?)", (mailbox,))}

                        def should_download(message, report_date):
                            previous = known.get(message["id"])
                            versions = {message.get("changeKey"), message.get("@odata.etag")}
                            return not (previous and previous[0] and previous[0] in versions and Path(previous[1]).is_file())

                        # Scan all matching metadata to catch late arrivals for historical gaps.
                        with MicrosoftGraphClient.from_environment(mailbox, logger) as client:
                            for message, report_date in client.iter_reports(should_download=should_download):
                                paths = dump_email(message, report_date, mailbox, ROOT / "output" / "emails")
                                stats["fetched"] += 1
                                ingested = ingest_exports(db, paths["json"], logger)
                                for key in ("imported", "failed"):
                                    stats[key] += ingested[key]
                    except Exception as exc:
                        db.rollback()
                        errors.append(f"Mailbox refresh failed: {type(exc).__name__}: {exc}")
                # A report that failed locally may have been repaired by the mailbox fetch.
                stats["failed"] = db.execute("SELECT count(*) FROM current_reports WHERE status='Processing Failed'").fetchone()[0]
                if stats["failed"]:
                    errors.append(f"{stats['failed']} report date(s) failed processing; inspect Reporting completeness.")
                status = "Failed" if errors else "Succeeded"
                error = "\n".join(errors) or None
                db.execute("UPDATE refresh_runs SET finished_at=?,status=?,fetched=?,imported=?,unchanged=?,failed=?,error=? WHERE id=?",
                           (datetime.now(EAT).isoformat(), status, stats["fetched"], stats["imported"], stats["unchanged"], stats["failed"], error, run_id))
                db.commit()
                for detail in errors:
                    logger.error(detail)
                logger.info("Refresh %s: %s %s", run_id, status, stats)
                return {"status": status, **stats, "error": error, "run_id": run_id}
    except Exception as exc:
        logger.error("Refresh could not finish: %s: %s", type(exc).__name__, exc)
        return {"status": "Failed", **stats, "error": f"{type(exc).__name__}: {exc}"}
    finally:
        for handler in list(logger.handlers):
            handler.close()
            logger.removeHandler(handler)



TASK_NAME = "Loop Financial Crime Daily Refresh"


def start_refresh():
    """The dashboard and launcher use the same background CLI as Task Scheduler."""
    return subprocess.Popen([sys.executable, str(ROOT / "refresh.py")], cwd=ROOT,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def task_command(args):
    return subprocess.run(args, capture_output=True, text=True, timeout=30,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def schedule_status():
    if os.name != "nt":
        return {"installed": False, "message": "Daily refresh: schedule refresh.py on this host."}
    result = task_command(["schtasks.exe", "/Query", "/TN", TASK_NAME, "/XML"])
    installed = result.returncode == 0 and "<Enabled>false</Enabled>" not in result.stdout
    return {"installed": installed, "message": "Daily refresh: 10:30 Nairobi, hourly catch-up for 12 hours; Windows user must be logged in and PC awake." if installed else "Daily refresh is not enabled. Run: python refresh.py --install-schedule"}


def install_schedule(force=False):
    state = schedule_status()
    if state["installed"] and not force:
        return state
    if os.name != "nt":
        return state
    user = task_command(["whoami.exe", "/user", "/fo", "csv", "/nh"])
    if user.returncode:
        raise RuntimeError(user.stderr.strip())
    sid = list(csv.reader(io.StringIO(user.stdout.strip())))[0][-1]
    interpreter = Path(sys.executable).with_name("pythonw.exe")
    if not interpreter.exists():
        interpreter = Path(sys.executable)
    boundary = datetime.now(EAT).strftime("%Y-%m-%d") + "T10:30:00+03:00"
    xml = f'''<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
 <RegistrationInfo><Description>Financial Crime email refresh and SQLite ingestion</Description></RegistrationInfo>
 <Triggers><CalendarTrigger><Repetition><Interval>PT1H</Interval><Duration>PT12H</Duration><StopAtDurationEnd>false</StopAtDurationEnd></Repetition><StartBoundary>{boundary}</StartBoundary><Enabled>true</Enabled><ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay></CalendarTrigger><LogonTrigger><Enabled>true</Enabled><UserId>{escape(sid)}</UserId></LogonTrigger></Triggers>
 <Principals><Principal id="Author"><UserId>{escape(sid)}</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
 <Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy><DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries><StopIfGoingOnBatteries>false</StopIfGoingOnBatteries><StartWhenAvailable>true</StartWhenAvailable><Enabled>true</Enabled><ExecutionTimeLimit>PT30M</ExecutionTimeLimit><RestartOnFailure><Interval>PT15M</Interval><Count>3</Count></RestartOnFailure></Settings>
 <Actions Context="Author"><Exec><Command>{escape(str(interpreter))}</Command><Arguments>"{escape(str(ROOT / 'refresh.py'))}" --scheduled</Arguments><WorkingDirectory>{escape(str(ROOT))}</WorkingDirectory></Exec></Actions>
</Task>'''
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "refresh.xml"
        path.write_text(xml, encoding="utf-16")
        result = task_command(["schtasks.exe", "/Create", "/TN", TASK_NAME, "/XML", str(path), "/F"])
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip())
    return schedule_status()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local-only", action="store_true")
    parser.add_argument("--master", type=Path)
    parser.add_argument("--scheduled", action="store_true")
    parser.add_argument("--install-schedule", action="store_true")
    args = parser.parse_args()
    if args.install_schedule:
        state = install_schedule(force=True)
        print(state["message"])
        raise SystemExit(0 if state["installed"] else 1)
    result = run_refresh(args.local_only, args.master, args.scheduled)
    raise SystemExit(0 if result["status"] in ("Succeeded", "Skipped") else 1)
