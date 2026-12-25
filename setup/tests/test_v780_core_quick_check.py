# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.8.0: Setup's install check is the quick one; the full 166 run on the test machines and from Diagnostics.

core_acceptance.py --quick runs a fixed list of 22 of the 166 retained tests (what can differ from one computer to
another: storage, folder permissions, two programs using the memory at once, hooks, starting its own programs, local
search), with its own count, each name checked against the packaged inventory. Without --quick the full check runs exactly as before. Setup's install
runs the quick check and reuses only a quick pass of the identical runner, payload and runtime. Diagnostics' Run the
full check runs all 166 in the background and never writes Setup's state.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

import core_acceptance as ca
from pmsetup import readiness
from pmsetup.system import SetupError, read_json, write_json


def test_the_quick_list_is_fixed_named_once_and_drawn_from_the_retained_classes():
    assert len(ca.QUICK) == ca.QUICK_EXPECTED == readiness.QUICK_ACCEPTANCE_METHODS == 22
    assert len(set(ca.QUICK)) == len(ca.QUICK)
    classes = set(ca.CLASSES)
    assert all(name.rsplit('.', 1)[0] in classes for name in ca.QUICK)
    assert 'quick' in ca.QUICK_SCOPE.lower() and '22 of the 166' in ca.QUICK_SCOPE
    # the longest test shares its group with the five shortest: indices 0, 4, 8, 12, 16, 20 run in group 0 of 4
    assert ca.QUICK[0].endswith('test_fresh_private_mcp_environment_has_its_required_runtime')


def test_a_missing_or_renamed_quick_test_fails_the_check_and_never_shrinks_it():
    tests = [SimpleNamespace(id=lambda name=name: name) for name in ca.QUICK + ['other.Tests.test_x']]
    assert [t.id() for t in ca.quick_inventory(tests)] == ca.QUICK
    with pytest.raises(RuntimeError, match='not in the packaged inventory'):
        ca.quick_inventory(tests[1:])


class FakeChild:
    """Stands in for core_acceptance's group processes; records how each was started."""
    launched = []
    ids = []

    def __init__(self, args, stdout=None, stderr=None):
        self.args = [str(a) for a in args]
        FakeChild.launched.append(self.args)
        out = Path(self.args[self.args.index('--evidence') + 1])
        shard, shards = int(self.args[self.args.index('--shard') + 1]), int(self.args[self.args.index('--shards') + 1])
        ids = [test for i, test in enumerate(FakeChild.ids) if i % shards == shard]
        result = {'methods': len(ids), 'expected_methods': len(ids), 'failure_reports': 0, 'error_reports': 0,
                  'skipped': 0, 'successful': True, 'selected_test_ids': ids, 'failed_test_ids': [],
                  'elapsed_seconds': 1.0}
        self.returncode = 0
        (out / 'RESULT.json').write_text(json.dumps(result))
        (out / 'progress.json').write_text(json.dumps({'completed': len(ids), 'total': len(ids)}))

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode

    def terminate(self):
        pass


def run_main(tmp_path, monkeypatch, *flags):
    monkeypatch.setattr(os, 'environ', dict(os.environ))
    monkeypatch.setattr(ca, 'subprocess', SimpleNamespace(Popen=FakeChild, STDOUT=subprocess.STDOUT,
                                                         TimeoutExpired=subprocess.TimeoutExpired))
    monkeypatch.setattr(ca, 'candidate_version', lambda root: '7.8.0')
    monkeypatch.setattr(ca.os, 'cpu_count', lambda: 4)
    FakeChild.launched = []
    evidence = tmp_path / 'evidence'
    monkeypatch.setattr(sys, 'argv', ['core_acceptance.py', '--candidate', str(tmp_path), '--evidence', str(evidence),
                                      *flags])
    code = ca.main()
    return code, json.loads((evidence / 'RESULT.json').read_text())


def test_quick_mode_runs_its_own_list_in_four_groups_and_says_so(tmp_path, monkeypatch):
    FakeChild.ids = list(ca.QUICK)
    code, report = run_main(tmp_path, monkeypatch, '--quick')
    assert code == 0 and report['successful'] is True
    assert report['expected_methods'] == report['methods'] == 22 and report['mode'] == 'quick'
    assert report['scope'] == ca.QUICK_SCOPE
    assert len(FakeChild.launched) == 4 and all('--quick' in args for args in FakeChild.launched)


def test_the_full_check_is_unchanged(tmp_path, monkeypatch):
    FakeChild.ids = ['mod.Class.test_%03d' % i for i in range(ca.EXPECTED)]
    code, report = run_main(tmp_path, monkeypatch)
    assert code == 0 and report['methods'] == report['expected_methods'] == 166
    assert 'mode' not in report and report['scope'] == ca.SCOPE
    assert not any('--quick' in args for args in FakeChild.launched)


def test_a_quick_recheck_keeps_the_quick_count(tmp_path):
    reports = [{'methods': 5, 'expected_methods': 5, 'selected_test_ids': ca.QUICK[i::4], 'failed_test_ids': [],
                'skipped': 0, 'process_exit': 0} for i in range(4)]
    for r in reports:
        r['methods'] = r['expected_methods'] = len(r['selected_test_ids'])
    report = {'expected_methods': 22, 'methods': 22, 'failure_reports': 1, 'error_reports': 0, 'skipped': 0,
              'successful': False, 'mode': 'quick'}
    again = {'successful': True, 'skipped': 0, 'selected_test_ids': [ca.QUICK[3]], 'methods': 1}
    merged = ca.merge_recheck(report, reports, [ca.QUICK[3]], again, 0)
    assert merged['successful'] is True and merged['mode'] == 'quick'


def test_a_real_quick_child_resolves_every_name_against_the_package(tmp_path, package):
    """Every quick name must be a current inventory method: a child that selects one of them runs it for real."""
    evidence = tmp_path / 'quick'
    last = len(ca.QUICK) - 1
    run = subprocess.run([sys.executable, '-B', str(Path(ca.__file__)), '--candidate', str(package), '--evidence',
                          str(evidence), '--shard', str(last), '--shards', str(len(ca.QUICK)), '--quick'],
                         capture_output=True, text=True, timeout=600,
                         env=dict(os.environ, MEMORY_DIRECT_IO='1', PROJECT_MEMORY_HOUSEKEEPING='0'))
    report = json.loads((evidence / 'RESULT.json').read_text())
    assert report['selected_test_ids'] == [ca.QUICK[last]] and report['methods'] == 1, run.stdout + run.stderr
    assert report['successful'] is True and run.returncode == 0


# ── Setup's side ─────────────────────────────────────────────────────────────────────────────────────────

def identity_files(loc):
    runtime = loc.release / 'python'
    runtime.mkdir(parents=True)
    (runtime / 'runtime.py').write_text('verified runtime')
    (loc.release / 'app').mkdir(parents=True)
    (loc.release / 'app' / 'core_acceptance.py').write_text('runner')
    return {'payloads': {loc.platform_key: {'sha256': 'a' * 64, 'root': 'ENGINE'}}, 'engine_acceptance_methods': 166}


def test_the_install_identity_is_the_quick_check_and_the_full_identity_is_unchanged(loc):
    manifest = identity_files(loc)
    full = readiness.acceptance_identity(loc, manifest)
    quick = readiness.acceptance_identity(loc, manifest, quick=True)
    assert 'mode' not in full and full['expected_methods'] == 166
    assert quick == dict(full, mode='quick', expected_methods=22)
    report = loc.data / 'diagnostics' / 'quick' / 'RESULT.json'
    write_json(report, {'successful': True, 'methods': 22, 'failure_reports': 0, 'error_reports': 0, 'skipped': 0})
    from pmsetup.system import digest
    previous = {'successful': True, 'identity': quick, 'report': str(report), 'report_sha256': digest(report)}
    assert readiness.acceptance_reusable(loc, previous, quick)
    assert not readiness.acceptance_reusable(loc, previous, full), 'a quick pass is never taken for a full one'
    assert not readiness.acceptance_reusable(loc, dict(previous, identity=full), quick), 'nor the other way round'


def fake_check(report, calls):
    def run_check(loc, package, evidence, *, quick, total, emit, cancel, stage='tests', popen=None):
        calls.append({'quick': quick, 'total': total, 'stage': stage})
        evidence.mkdir(parents=True, exist_ok=True)
        write_json(evidence / 'RESULT.json', report)
        emit(stage, f'Completed {total} of {total} engine tests', 100)
        return read_json(evidence / 'RESULT.json'), 0 if report.get('successful') else 1
    return run_check


def test_install_runs_the_quick_check_and_keeps_it_as_a_quick_pass(loc, monkeypatch):
    import pmsetup.engine as module
    manifest = identity_files(loc)
    calls, lines = [], []
    setup = module.Engine(loc, emit=lambda *a: lines.append(a))
    monkeypatch.setattr(setup, 'manifest', lambda: manifest)
    passed = {'successful': True, 'methods': 22, 'expected_methods': 22, 'failure_reports': 0, 'error_reports': 0,
              'skipped': 0, 'mode': 'quick', 'platform': 'test'}
    monkeypatch.setattr(module, 'run_check', fake_check(passed, calls))
    setup.acceptance(loc.release / 'package' / 'ENGINE')
    assert calls == [{'quick': True, 'total': 22, 'stage': 'tests'}]
    kept = read_json(loc.state_file)['last_acceptance']
    assert kept['mode'] == 'quick' and kept['identity']['mode'] == 'quick' and kept['methods'] == 22
    assert any('storage, folder permissions, two programs using the memory at once' in str(line[1]) for line in lines)
    assert lines[-1][1] == '22 acceptance tests passed'
    setup.acceptance(loc.release / 'package' / 'ENGINE')
    assert len(calls) == 1 and lines[-1][1].startswith('Reusing 22 passed tests'), 'the same release reuses its pass'


def test_a_report_that_is_not_the_quick_check_is_refused(loc, monkeypatch):
    import pmsetup.engine as module
    manifest = identity_files(loc)
    setup = module.Engine(loc)
    monkeypatch.setattr(setup, 'manifest', lambda: manifest)
    full = {'successful': True, 'methods': 22, 'failure_reports': 0, 'error_reports': 0, 'skipped': 0}
    monkeypatch.setattr(module, 'run_check', fake_check(full, []))
    with pytest.raises(SetupError) as refused:
        setup.acceptance(loc.release / 'package' / 'ENGINE')
    assert refused.value.code == 'ACCEPTANCE_INVENTORY'


class FakeProcess:
    """A core_acceptance run that reports progress twice, then a result."""
    def __init__(self, args, stdout=None, stderr=None, env=None, creationflags=0):
        self.args = args
        self.evidence = Path(args[args.index('--evidence') + 1])
        self.polls = 0
        self.returncode = None

    def poll(self):
        self.polls += 1
        if self.polls == 1:
            (self.evidence / 'progress.json').write_text(json.dumps({'completed': 7, 'total': 22}))
            return None
        if self.polls == 2:
            return None
        (self.evidence / 'RESULT.json').write_text(json.dumps({'successful': True, 'methods': 22, 'mode': 'quick'}))
        self.returncode = 0
        return 0

    def terminate(self):
        pass

    def wait(self, timeout=None):
        return 0


def test_run_check_starts_the_installed_runner_with_the_quick_flag_and_shows_progress(loc):
    from pmsetup.engine import run_check
    started, lines = [], []

    def popen(args, **kwargs):
        started.append(args)
        return FakeProcess(args, **kwargs)
    report, code = run_check(loc, loc.release / 'package' / 'ENGINE', loc.data / 'diagnostics' / 'run', quick=True,
                             total=22, emit=lambda *a: lines.append(a), cancel=threading.Event(), popen=popen)
    assert code == 0 and report['mode'] == 'quick'
    assert started[0][1] == str(loc.release / 'app' / 'core_acceptance.py') and started[0][-1] == '--quick'
    assert ('tests', 'Completed 7 of 22 engine tests', 31) in lines
    report, _ = run_check(loc, loc.release / 'package' / 'ENGINE', loc.data / 'diagnostics' / 'full', quick=False,
                          total=166, emit=lambda *a: None, cancel=threading.Event(), popen=popen)
    assert '--quick' not in started[1]


def test_the_full_check_runs_all_tests_and_never_writes_setups_state(loc, monkeypatch):
    import pmsetup.engine as module
    manifest = identity_files(loc)
    (loc.release / 'package' / 'ENGINE').mkdir(parents=True)
    loc.interpreter.parent.mkdir(parents=True, exist_ok=True)
    loc.interpreter.write_text('')
    from pmsetup import VERSION
    write_json(loc.state_file, {'format': 2, 'product_version': VERSION, 'integrations': {}, 'files': {}, 'hooks': {}})
    before = loc.state_file.read_bytes()
    calls, lines = [], []
    passed = {'successful': True, 'methods': 166, 'expected_methods': 166, 'failure_reports': 0, 'error_reports': 0,
              'skipped': 0, 'elapsed_seconds': 75.4}
    monkeypatch.setattr(module, 'run_check', fake_check(passed, calls))
    setup = module.Engine(loc)
    monkeypatch.setattr(setup, 'manifest', lambda: manifest)
    summary = setup.full_check(lambda *a: lines.append(a), threading.Event())
    assert calls == [{'quick': False, 'total': 166, 'stage': 'full_check'}]
    assert summary['status'] == 'passed' and summary['line'] == 'Full check passed: 166 of 166 engine tests (it took 1 min 15 s).'
    assert loc.state_file.read_bytes() == before, "Setup's state file is never written by the full check"
    assert module.last_full_check(loc.data)['line'] == summary['line']
    report = json.loads(module.Engine(loc).diagnostics(test_search=False))
    row = next(c for c in report['checks'] if c['component'] == 'Full engine check')
    assert row['status'] == 'passed' and row['detail'] == summary['line']


def test_a_failed_or_stopped_full_check_says_so(loc):
    from pmsetup.engine import full_check_summary
    failed = full_check_summary({'successful': False, 'methods': 166, 'failure_reports': 2, 'error_reports': 0,
                                 'elapsed_seconds': 40}, 1, 'x', 166)
    assert failed['status'] == 'needs_attention' and failed['line'].startswith('Full check: 2 of 166 engine tests did not pass')
    stopped = full_check_summary({'successful': False, 'methods': 30, 'failure_reports': 0, 'error_reports': 0}, 1, 'x', 166)
    assert stopped['line'].startswith('Full check did not finish: 30 of 166 engine tests ran')
    quick = full_check_summary({'successful': True, 'methods': 166, 'mode': 'quick'}, 0, 'x', 166)
    assert quick['status'] == 'needs_attention', 'only a full run counts as the full check'


def test_nothing_installed_means_nothing_to_check(loc, monkeypatch):
    import pmsetup.engine as module
    setup = module.Engine(loc)
    monkeypatch.setattr(setup, 'manifest', lambda: identity_files(loc))
    with pytest.raises(SetupError) as refused:
        setup.full_check(lambda *a: None, threading.Event())
    assert refused.value.code == 'NOT_INSTALLED'


def test_diagnostics_offers_the_full_check_in_its_own_background_job(loc, monkeypatch):
    from PySide6.QtWidgets import QApplication
    from pmsetup.gui import SetupWindow
    from pmsetup.system import Host
    import pmsetup.engine as module
    gate = threading.Event()

    def full_check(self, emit, cancel):
        emit('full_check', 'Completed 3 of 166 engine tests', 2)
        gate.wait(10)
        return {'status': 'passed', 'line': 'Full check passed: 166 of 166 engine tests (it took 2 s).'}
    monkeypatch.setattr(module.Engine, 'full_check', full_check)
    monkeypatch.setattr('pmsetup.search_model.this_computer', lambda: {'system': 'Darwin', 'memory_gb': 16, 'chip': 'Apple M2'})
    app = QApplication.instance() or QApplication([])
    window = SetupWindow(loc, hosts=[Host('codex', 'Codex', True)])
    try:
        assert window.full_check_button.text() == 'Run the full check'
        window.toggle_full_check()
        deadline = time.monotonic() + 10
        while 'Completed 3 of 166' not in window.full_check_note.text() and time.monotonic() < deadline:
            app.processEvents(); time.sleep(.02)
        assert 'Install / update and Finish now wait until it has finished' in window.full_check_note.text()
        assert window.full_check_button.text() == 'Stop the full check'
        assert not (window.job and window.job.isRunning()), 'the full check never takes the window\'s main job'
        gate.set()
        window.full_check_job.wait(10000)
        deadline = time.monotonic() + 10
        while window.full_check_button.text() != 'Run the full check' and time.monotonic() < deadline:
            app.processEvents(); time.sleep(.02)
        assert window.full_check_note.text() == 'Full check passed: 166 of 166 engine tests (it took 2 s).'
    finally:
        gate.set()
        window.close(); app.processEvents()
