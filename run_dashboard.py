"""Start the dashboard with: python run_dashboard.py"""
import argparse
import importlib.util
import os
from pathlib import Path
import socket
import subprocess
import sys

ROOT = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8501)
    parser.add_argument("--no-schedule", action="store_true", help="Local data only; skip automatic Outlook checks")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", args.port))
        except OSError:
            print(f"Port {args.port} is already in use or unavailable.")
            print(f"Check the existing server: http://127.0.0.1:{args.port}")
            print("To start on another port: python run_dashboard.py --port 8502")
            return 0
    if any(importlib.util.find_spec(name) is None for name in ("streamlit", "pandas", "bs4", "openpyxl", "dotenv", "requests")):
        python = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        if python.exists() and python.resolve() != Path(sys.executable).resolve():
            return subprocess.call([str(python), __file__, *sys.argv[1:]], cwd=ROOT)
        print("Install requirements: python -m pip install -r requirements.txt")
        return 1
    from refresh import install_schedule, run_refresh, start_refresh
    print("Historical import:", run_refresh(local_only=True)["status"])
    if not args.no_schedule:
        try:
            print(install_schedule()["message"])
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            print("Daily scheduling unavailable:", exc)
        start_refresh()
    return subprocess.call([sys.executable, "-m", "streamlit", "run", str(ROOT / "dashboard.py"),
        "--server.address=127.0.0.1", f"--server.port={args.port}", "--browser.gatherUsageStats=false"], cwd=ROOT)


if __name__ == "__main__":
    raise SystemExit(main())
