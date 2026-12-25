#!/usr/bin/env python3
# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Run the preserved upgrade/vector/idempotence test against actual 6.0.3 ZIP helpers.

Usage: python3 -B release-tests/audit_v603_upgrade.py original-mac.zip original-windows.zip
Each ZIP helper is tested in offline copy mode and direct mode, in disposable projects.
This is additional audit evidence, not a replacement for native-platform acceptance.
"""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import sqlite3
import sys
import tempfile
import unittest
import zipfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline_zips', nargs='+', type=Path)
    parser.add_argument('--report', type=Path, default=Path(__file__).resolve().parents[1] / 'UPGRADE-AUDIT.json')
    args = parser.parse_args()
    import test_patch_regressions as tests
    original_cli = tests.PM601Acceptance.run_cli
    results = []
    with tempfile.TemporaryDirectory(prefix='pm604-actual-upgrade-') as tmp:
        for archive_path in args.baseline_zips:
            with zipfile.ZipFile(archive_path) as archive:
                candidates = [n for n in archive.namelist() if n.endswith('codex-skills-folder/project-memory/scripts/memory_db.py') and '__MACOSX/' not in n]
                if len(candidates) != 1: raise SystemExit('expected one canonical helper in ' + archive_path.name)
                data = archive.read(candidates[0])
            legacy = Path(tmp) / 'original_603.py'; legacy.write_bytes(data)
            tests.LEGACY_V60_HELPER = legacy
            for direct in (False, True):
                def run_cli(self, root, *args, _direct=direct, **kwargs):
                    kwargs['direct'] = _direct
                    kwargs['env'] = dict(kwargs.get('env') or {}, MEMORY_DIRECT_IO='1' if _direct else '0')
                    return original_cli(self, root, *args, **kwargs)
                tests.PM601Acceptance.run_cli = run_cli
                suite = unittest.defaultTestLoader.loadTestsFromName(
                    'PM601Acceptance.test_039_v600_patch_upgrade_preserves_vectors_and_is_idempotent', tests)
                output = io.StringIO()
                result = unittest.TextTestRunner(stream=output, verbosity=2).run(suite)
                item = {'baseline_zip': archive_path.name, 'baseline_zip_sha256': hashlib.sha256(archive_path.read_bytes()).hexdigest(),
                        'baseline_helper_sha256': hashlib.sha256(data).hexdigest(), 'mode': 'direct' if direct else 'offline-copy',
                        'tests_run': result.testsRun, 'passed': result.wasSuccessful(), 'skipped': len(result.skipped)}
                if not result.wasSuccessful(): print(output.getvalue(), file=sys.stderr)
                results.append(item)
    report = {'target_version': '6.0.4', 'actual_host': platform.platform(), 'sqlite_version': sqlite3.sqlite_version,
              'scope': 'Existing upgrade test: rows, checkpoint tables, exact vector bytes, older backups, patch backups, and repeat-upgrade idempotence',
              'helper_sha256': hashlib.sha256(tests.HELPER.read_bytes()).hexdigest(), 'results': results,
              'successful': all(x['passed'] and not x['skipped'] for x in results)}
    args.report.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report, indent=2))
    return 0 if report['successful'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
