# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.5 Windows build 2: a test that fails under the parallel load is re-run once, alone.

A live Windows install check (Windows 11 on ARM, x64
emulation) passed 165 of 166: the one failure was the human-wait test, whose engine
request has a 1-second processing budget, run first in a group while four groups started
at once. Setup now re-runs at most a few such failures once on their own and records both
results; a real fault fails again and the install check still stops.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

import core_acceptance as ca

IDS = ['mod.Class.test_%03d' % i for i in range(ca.EXPECTED)]


def group(shard, shards=4, failed=(), methods=None, skipped=0, exit_code=None):
    ids = [test for i, test in enumerate(IDS) if i % shards == shard]
    return {'methods': len(ids) if methods is None else methods, 'expected_methods': len(ids),
            'failure_reports': len(failed), 'error_reports': 0, 'skipped': skipped,
            'successful': not failed and not skipped, 'selected_test_ids': ids, 'failed_test_ids': list(failed),
            'process_exit': (1 if failed else 0) if exit_code is None else exit_code}


def groups(failed=()):
    return [group(i, failed=[t for t in failed if IDS.index(t) % 4 == i]) for i in range(4)]


def test_only_a_few_known_failures_in_complete_groups_are_rechecked():
    one = [IDS[2]]
    assert ca.recheck_plan(groups(one), 1114) == one
    assert ca.recheck_plan(groups([]), 100) == []
    many = IDS[:ca.RECHECK_LIMIT + 1]
    assert ca.recheck_plan(groups(many), 100) == [], 'Many failures are not a timing hiccup'
    assert ca.recheck_plan(groups(IDS[:ca.RECHECK_LIMIT]), 100) == IDS[:ca.RECHECK_LIMIT]
    assert ca.recheck_plan(groups(one), ca.RECHECK_BEFORE_SECONDS + 1) == [], 'No time left before Setup stops'


@pytest.mark.parametrize('broken', ['crashed', 'incomplete', 'skipped', 'unknown_id', 'odd_exit'])
def test_nothing_is_rechecked_unless_every_group_finished_its_whole_selection(broken):
    reports = groups([IDS[5]])
    if broken == 'crashed':
        reports[3] = {'methods': 0, 'failure_reports': 0, 'error_reports': 1, 'skipped': 0, 'successful': False,
                      'selected_test_ids': [], 'process_exit': 1}
    elif broken == 'incomplete':
        reports[0]['methods'] -= 1
    elif broken == 'skipped':
        reports[2]['skipped'] = 1
    elif broken == 'unknown_id':
        reports[1]['failed_test_ids'] = ['setUpClass (mod.Class)']
    else:
        reports[1]['process_exit'] = -9
    assert ca.recheck_plan(reports, 100) == []


def first_pass(reports):
    ids = [t for r in reports for t in r['selected_test_ids']]
    return {'expected_methods': ca.EXPECTED, 'methods': sum(r['methods'] for r in reports),
            'failure_reports': sum(r['failure_reports'] for r in reports), 'error_reports': 0,
            'skipped': 0, 'successful': False, 'ids': ids}


def test_a_passing_recheck_passes_and_both_results_stay_recorded():
    failed = [IDS[2]]
    reports = groups(failed)
    again = {'methods': 1, 'failure_reports': 0, 'error_reports': 0, 'skipped': 0, 'successful': True,
             'selected_test_ids': failed, 'elapsed_seconds': 6.2}
    merged = ca.merge_recheck(first_pass(reports), reports, failed, again, 0)
    assert merged['successful'] is True and merged['failure_reports'] == 0 and merged['error_reports'] == 0
    assert merged['first_pass'] == {'failure_reports': 1, 'error_reports': 0, 'failed_test_ids': failed}
    assert merged['recheck']['successful'] is True and merged['recheck']['test_ids'] == failed


@pytest.mark.parametrize('case', ['fails_again', 'timed_out', 'different_tests', 'skipped', 'no_report'])
def test_anything_short_of_a_clean_recheck_still_fails(case):
    failed = [IDS[2]]
    reports = groups(failed)
    again = {'methods': 1, 'failure_reports': 0, 'error_reports': 0, 'skipped': 0, 'successful': True,
             'selected_test_ids': failed}
    code = 0
    if case == 'fails_again':
        again.update(failure_reports=1, successful=False); code = 1
    elif case == 'timed_out':
        code = None
    elif case == 'different_tests':
        again['selected_test_ids'] = [IDS[3]]
    elif case == 'skipped':
        again['skipped'] = 1
    else:
        again = {}
    merged = ca.merge_recheck(first_pass(reports), reports, failed, again, code)
    assert merged['successful'] is False and merged['failure_reports'] == 1
    assert merged['recheck']['successful'] is False and merged['first_pass']['failed_test_ids'] == failed


class FakeChild:
    """Stands in for core_acceptance child processes: four groups, then the re-check."""
    recheck_passes = True
    launched = []

    def __init__(self, args, stdout=None, stderr=None):
        self.args = [str(a) for a in args]
        FakeChild.launched.append(self.args)
        out = Path(self.args[self.args.index('--evidence') + 1])
        if '--recheck-ids' in self.args:
            ids = json.loads(Path(self.args[self.args.index('--recheck-ids') + 1]).read_text())
            ok = FakeChild.recheck_passes
            result = {'methods': len(ids), 'expected_methods': len(ids), 'failure_reports': 0 if ok else len(ids),
                      'error_reports': 0, 'skipped': 0, 'successful': ok, 'selected_test_ids': ids,
                      'failed_test_ids': [] if ok else ids, 'elapsed_seconds': 4.0}
        else:
            shard, shards = int(self.args[self.args.index('--shard') + 1]), int(self.args[self.args.index('--shards') + 1])
            result = group(shard, shards, failed=[IDS[1]] if shard == 1 else [])
            result.pop('process_exit')
        self.returncode = 0 if result['successful'] else 1
        (out / 'RESULT.json').write_text(json.dumps(result))
        (out / 'progress.json').write_text(json.dumps({'completed': result['methods'], 'total': result['expected_methods']}))

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode

    def terminate(self):
        pass


@pytest.mark.parametrize('recheck_passes', [True, False])
def test_the_runner_rechecks_once_alone_and_writes_one_honest_report(tmp_path, monkeypatch, recheck_passes):
    monkeypatch.setattr(os, 'environ', dict(os.environ))
    # Only the runner's own child launches are replaced; the real module stays intact for
    # everything else (platform.platform() itself starts `uname`).
    monkeypatch.setattr(ca, 'subprocess', SimpleNamespace(Popen=FakeChild, STDOUT=subprocess.STDOUT,
                                                         TimeoutExpired=subprocess.TimeoutExpired))
    monkeypatch.setattr(ca, 'candidate_version', lambda root: '6.6.5')
    monkeypatch.setattr(ca.os, 'cpu_count', lambda: 4)
    FakeChild.recheck_passes, FakeChild.launched = recheck_passes, []
    evidence = tmp_path / 'evidence'
    monkeypatch.setattr(sys, 'argv', ['core_acceptance.py', '--candidate', str(tmp_path), '--evidence', str(evidence)])
    assert ca.main() == (0 if recheck_passes else 1)
    rechecks = [args for args in FakeChild.launched if '--recheck-ids' in args]
    assert len(FakeChild.launched) == 5 and len(rechecks) == 1
    assert rechecks[0][rechecks[0].index('--shards') + 1] == '1', 'The re-check runs alone, in one process'
    report = json.loads((evidence / 'RESULT.json').read_text())
    assert report['first_pass']['failed_test_ids'] == [IDS[1]] and report['recheck']['test_ids'] == [IDS[1]]
    assert report['successful'] is recheck_passes and report['methods'] == ca.EXPECTED
    assert 're-run once on its own' in report['scope']
    assert json.loads((evidence / 'recheck/ids.json').read_text()) == [IDS[1]]


def test_a_real_recheck_child_runs_exactly_the_named_inventory_methods(tmp_path, package):
    name = 'test_native_confirmation_wait.NativeWaitTests.test_human_wait_longer_than_processing_budget_can_finish'
    ids = tmp_path / 'ids.json'; ids.write_text(json.dumps([name]))
    evidence = tmp_path / 'recheck'
    run = subprocess.run([sys.executable, '-B', str(Path(ca.__file__)), '--candidate', str(package), '--evidence', str(evidence),
                          '--shard', '0', '--shards', '1', '--recheck-ids', str(ids)],
                         capture_output=True, text=True, timeout=600,
                         env=dict(os.environ, MEMORY_DIRECT_IO='1', PROJECT_MEMORY_HOUSEKEEPING='0'))
    report = json.loads((evidence / 'RESULT.json').read_text())
    assert report['selected_test_ids'] == [name] and report['methods'] == 1, run.stdout + run.stderr
    assert report['successful'] is True and report['failed_test_ids'] == [] and run.returncode == 0
    ids.write_text(json.dumps(['test_native_confirmation_wait.NativeWaitTests.no_such_test']))
    refused = subprocess.run([sys.executable, '-B', str(Path(ca.__file__)), '--candidate', str(package), '--evidence',
                              str(tmp_path / 'refused'), '--shard', '0', '--shards', '1', '--recheck-ids', str(ids)],
                             capture_output=True, text=True, timeout=600)
    assert refused.returncode != 0 and 'current inventory methods' in refused.stderr


def test_setup_shows_the_recheck_and_names_it_in_the_result(loc, monkeypatch):
    from pmsetup.engine import recheck_message
    assert recheck_message(1) == "One test didn't pass the first time. Checking it again on its own"
    assert recheck_message(2).startswith("2 tests didn't pass the first time")
