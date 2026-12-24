"""Run the regression suite in a disposable local PostgreSQL/pgvector cluster.

No business DSN is read. The cluster uses only a private Unix socket and is stopped
in finally, including test failures. Real upstream models/data are not contacted.
"""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, default=ROOT / "reports/rag-modes-evaluation.json")
    parser.add_argument("pytest_args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    for binary in ("initdb", "pg_ctl"):
        if not shutil.which(binary):
            parser.error(f"local PostgreSQL binary required: {binary}")
    args.report.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="smart-money-rag-modes-") as directory:
        root = Path(directory)
        socket = root / "socket"
        socket.mkdir()
        data = root / "data"
        initialized = subprocess.run(
            ["initdb", "-D", str(data), "-A", "trust", "-U", "sm_test_admin", "--no-locale", "-E", "UTF8"],
            capture_output=True,
            text=True,
        )
        if initialized.returncode:
            print(initialized.stderr, file=sys.stderr)
            return initialized.returncode
        (data / "postgresql.auto.conf").write_text(
            f"listen_addresses = ''\nunix_socket_directories = '{socket}'\nport = 55439\n"
        )
        started = False
        try:
            start = subprocess.run(
                ["pg_ctl", "-D", str(data), "-l", str(root / "postgres.log"), "start"],
                capture_output=True,
                text=True,
            )
            if start.returncode:
                print(start.stderr, file=sys.stderr)
                print((root / "postgres.log").read_text(), file=sys.stderr)
                return start.returncode
            started = True
            env = os.environ.copy()
            env["SM_TEST_ADMIN_DSN"] = f"host={socket} port=55439 user=sm_test_admin dbname=postgres"
            env["SM_RAG_MODES_REPORT"] = str(args.report.resolve())
            env["SM_WALLET_DATASET_REPORT"] = str(
                (ROOT / "reports/wallets-1000-rag-evaluation.json").resolve()
            )
            test_args = args.pytest_args
            if test_args[:1] == ["--"]:
                test_args = test_args[1:]
            test_args = test_args or ["-q", "-m", "not live_jev", "--tb=short"]
            previous_report_time = args.report.stat().st_mtime_ns if args.report.exists() else None
            v3_report = ROOT / "reports/rag-v6-paired-evaluation.json"
            previous_v3_time = v3_report.stat().st_mtime_ns if v3_report.exists() else None
            result = subprocess.run(
                [sys.executable, "-m", "pytest", *test_args],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
            )
            log = result.stdout + result.stderr
            (ROOT / "reports/rag-modes-tests.log").write_text(log)
            print(log)
            if (
                result.returncode == 0
                and args.report.exists()
                and args.report.stat().st_mtime_ns != previous_report_time
            ):
                report = json.loads(args.report.read_text())
                print(
                    "paired_evaluation_v2="
                    + json.dumps({mode: report[mode]["score_summary"] for mode in ("baseline", "optimized")})
                )
            if (
                result.returncode == 0
                and v3_report.exists()
                and v3_report.stat().st_mtime_ns != previous_v3_time
            ):
                report = json.loads(v3_report.read_text())
                print(
                    "paired_evaluation_v6="
                    + json.dumps({mode: report[mode]["score_summary"] for mode in ("baseline", "optimized")})
                )
            return result.returncode
        finally:
            if started:
                subprocess.run(
                    ["pg_ctl", "-D", str(data), "stop", "-m", "fast"],
                    check=True,
                    capture_output=True,
                    text=True,
                )


if __name__ == "__main__":
    raise SystemExit(main())
