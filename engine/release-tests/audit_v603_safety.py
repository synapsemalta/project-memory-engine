#!/usr/bin/env python3
# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Reproduce R01-R06 against an original package, in disposable databases only.

A reproduced defect means the fixed-behavior assertion fails on the old helper.
Never run the old helper against real project data. This extracts only two known
source members, validates archive paths, and uses TemporaryDirectory fixtures.
"""
import argparse
import hashlib
import importlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import platform
import tempfile
import unittest
import zipfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline_zip', type=Path)
    parser.add_argument('--report', required=True, type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='pm604-baseline-') as tmp:
        release = Path(tmp)
        with zipfile.ZipFile(args.baseline_zip) as archive:
            for suffix in ('codex-skills-folder/project-memory/scripts/memory_db.py',
                           'codex-plugin-folder/project-memory/mcp-server/project_memory_server.py'):
                matches = [n for n in archive.namelist() if n.endswith(suffix) and '__MACOSX/' not in n]
                if len(matches) != 1: raise SystemExit('ambiguous member: ' + suffix)
                if '..' in PurePosixPath(matches[0]).parts: raise SystemExit('unsafe member')
                target = release / suffix; target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(archive.read(matches[0]))
        helper = release / 'codex-skills-folder/project-memory/scripts/memory_db.py'
        os.environ['PM604_HELPER'] = str(helper)
        tests = importlib.import_module('test_safety_patch')
        results = []
        for name in sorted(n for n in dir(tests.PM604Safety) if n.startswith('test_') and 73 <= int(n[5:8]) <= 78):
            stream = io.StringIO()
            result = unittest.TextTestRunner(stream=stream).run(unittest.TestSuite([tests.PM604Safety(name)]))
            item = {'test': name, 'defect_reproduced': len(result.failures) == 1 and not result.errors,
                    'fixed_behavior_assertion_passed': result.wasSuccessful(), 'errors': len(result.errors), 'skipped': len(result.skipped)}
            results.append(item)
        report = {'baseline_zip': args.baseline_zip.name, 'baseline_zip_sha256': hashlib.sha256(args.baseline_zip.read_bytes()).hexdigest(),
                  'baseline_helper_sha256': hashlib.sha256(helper.read_bytes()).hexdigest(), 'actual_host': platform.platform(),
                  'scope': 'R01-R06 original-source reproduction; failed fixed-behavior assertions are expected evidence of defects',
                  'results': results, 'all_six_reproduced': all(x['defect_reproduced'] for x in results)}
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report, indent=2))
    return 0 if report['all_six_reproduced'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
