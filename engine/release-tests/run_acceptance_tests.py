#!/usr/bin/env python3
# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Run the shipped Project Memory v6.0.4 acceptance suite and emit JSON evidence."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import sqlite3
import hashlib
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import unittest


TEST_ROOT = Path(__file__).resolve().parent
RELEASE_ROOT = TEST_ROOT.parent
EXPECTED_TOTAL = 97


class RecordingResult(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.successes: list[unittest.case.TestCase] = []

    def addSuccess(self, test):
        self.successes.append(test)
        super().addSuccess(test)


def host_version(executable: str) -> str | None:
    path = shutil.which(executable)
    if not path:
        return None
    try:
        result = subprocess.run(
            [path, "--version"], capture_output=True, text=True,
            check=False, timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    lines = (result.stdout or result.stderr).strip().splitlines()
    return lines[0] if lines else None


def test_label(test) -> str:
    return test.id().split(".")[-1]


def failure_entry(test, trace: str) -> dict:
    return {"test": test_label(test), "traceback": trace}


def build_report(result: RecordingResult, command: str) -> dict:
    failures = [failure_entry(test, trace) for test, trace in result.failures]
    errors = [failure_entry(test, trace) for test, trace in result.errors]
    skipped = [
        {"test": test_label(test), "reason": reason}
        for test, reason in result.skipped
    ]
    passed = len(result.successes)
    return {
        "release_version": "6.0.4",
        "test_command": command,
        "expected_total": EXPECTED_TOTAL,
        "tests_run": result.testsRun,
        "passed": passed,
        "failed": len(failures),
        "errors": len(errors),
        "skipped": len(skipped),
        "successful": result.wasSuccessful() and result.testsRun == EXPECTED_TOTAL,
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "python_version": platform.python_version(),
        "python_implementation": platform.python_implementation(),
        "platform": platform.platform(),
        "sqlite_version": sqlite3.sqlite_version,
        "helper_sha256": hashlib.sha256((RELEASE_ROOT / "codex-skills-folder/project-memory/scripts/memory_db.py").read_bytes()).hexdigest(),
        "candidate_revision": 2,
        "facade_sha256": hashlib.sha256((RELEASE_ROOT / "codex-plugin-folder/project-memory/mcp-server/project_memory_server.py").read_bytes()).hexdigest(),
        "hook_sha256": hashlib.sha256((RELEASE_ROOT / "codex-skills-folder/project-memory/scripts/continuity_hook.py").read_bytes()).hexdigest(),
        "test_sources_sha256": {p.relative_to(RELEASE_ROOT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                                for p in sorted(TEST_ROOT.rglob('*.py'))},
        "native_windows_validated": platform.system() == "Windows",
        "evidence_scope": "Python acceptance suite on the reported host; platform shell execution is separate",

        "claude_code_version": host_version("claude"),
        "codex_version": host_version("codex"),
        "passed_tests": sorted(test_label(test) for test in result.successes),
        "failures": failures,
        "errors_detail": errors,
        "skips": skipped,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "tests", nargs="*",
        help="Optional unittest names for a targeted development run.",
    )
    parser.add_argument(
        "--report", default=str(RELEASE_ROOT / "TEST-REPORT.json"),
        help="Machine-readable report path for a full run.",
    )
    parser.add_argument(
        "--no-report", action="store_true",
        help="Do not write TEST-REPORT.json.",
    )
    args = parser.parse_args(argv)

    os.environ.setdefault("PROJECT_MEMORY_RELEASE_ROOT", str(RELEASE_ROOT))
    os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    # 6.6.0: older suites expect queued follow-up jobs; 6.6.0 tests enable housekeeping.
    os.environ.setdefault("PROJECT_MEMORY_HOUSEKEEPING", "0")
    # 6.6.8 (F61): no detached background chores from test hooks or tool calls.
    os.environ.setdefault("PROJECT_MEMORY_BACKGROUND", "0")
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(TEST_ROOT))

    loader = unittest.defaultTestLoader
    if args.tests:
        suite = loader.loadTestsFromNames(args.tests)
    else:
        suite = unittest.TestSuite(loader.loadTestsFromName(path.stem) for path in sorted(TEST_ROOT.glob("test_*.py")) if not path.name.startswith("test_v610"))

    runner = unittest.TextTestRunner(verbosity=2, resultclass=RecordingResult)
    result: RecordingResult = runner.run(suite)
    targeted = bool(args.tests)
    command = "python3 release-tests/run_acceptance_tests.py"
    report = build_report(result, command)

    if targeted:
        print(f"Targeted acceptance result: {len(result.successes)}/{result.testsRun} passed")
    else:
        print(f"Project Memory v6.0.4 acceptance result: "
              f"{len(result.successes)}/{result.testsRun} passed")
        if result.testsRun != EXPECTED_TOTAL:
            print(f"ERROR: expected exactly {EXPECTED_TOTAL} tests", file=sys.stderr)

    if not args.no_report and not targeted:
        report_path = Path(args.report).resolve()
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(
            json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        print(f"Machine report: {report_path}")

    return 0 if result.wasSuccessful() and (targeted or result.testsRun == EXPECTED_TOTAL) else 1


if __name__ == "__main__":
    raise SystemExit(main())
