# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.8.0 review fixes: the quick install check, the graphics card advice and Diagnostics' full check.

- The quick list is what it says: real storage, folder-permission, hook, program-start and local-search tests plus
  the five tests where a second program uses the memory in the middle of a call. Tests of the engine's own rules, a
  wording test and a test whose only risk is a fixed one-second budget are out. A failed check names what did not
  pass, and blames a slow or busy computer only for a time-out. Quick mode keeps the full check's second chance.
- Graphics card advice: Windows lists at most about 4 GB of a card's memory, so a card at that size is never called
  too small; the driver number is read the way Windows writes it; the card with the most memory is the one judged;
  PowerShell gets no input; the card list is read once per Setup session.
- The full check: it cannot run beside Install / update or Finish now (either way round), a check the person stopped
  says so, the saved report names the tests that did not pass, and closing Setup says it is stopping the check.
Fakes only: no real PowerShell, Ollama or engine test runs here.
"""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import core_acceptance as ca
from pmsetup import ENGINE_VERSION, VERSION, readiness, search_model as sm
from pmsetup.system import Cancelled, Host, write_json

GB = 1024 ** 3
MODEL = sm.DEFAULT_MODEL
CROSS_PROCESS = [
    'test_v620_m2_recovery_05b.Recovery05BTests.test_input_and_external_callbacks_run_without_database_or_owner_guards',
    'test_v620_m2_recovery_05b.Recovery05BTests.test_new_notice_during_input_callback_discards_preflight_snapshot',
    'test_v620_m2_recovery_05b.Recovery05BTests.test_new_notice_during_external_callback_cannot_leave_ready_evidence',
    'test_native_confirmation_wait.NativeWaitTests.test_new_input_during_longer_form_wait_still_blocks',
    'test_recovery_631.RecoveryDetails.test_changed_checkpoint_before_registration_refuses_a_stale_prepared_view']
NOT_WHAT_DIFFERS = [          # the engine's own rules, a wording check and a fixed one-second budget
    'test_v620_m2_promotion_services.PromotionServiceTests.test_claim_renew_release_remain_fenced_and_authenticate_replay',
    'test_v621_native_binding.BindingTests.test_multiple_tasks_need_compare_and_swap_to_switch',
    'test_native_confirmation_wait.NativeWaitTests.test_human_timeout_is_not_misreported_as_storage_contention',
    'test_current_input_boundary.CurrentInputBoundaryTests.test_hook_notice_explains_boundary_and_preserves_readonly_exception']


# ── the quick list ───────────────────────────────────────────────────────────────────────────────────────

def test_the_quick_list_is_what_it_says_it_is():
    import pmsetup.engine as engine
    assert len(ca.QUICK) == len(set(ca.QUICK)) == ca.QUICK_EXPECTED == readiness.QUICK_ACCEPTANCE_METHODS == 22
    assert ca.QUICK == [row[0] for row in ca.QUICK_CHECKS]
    assert set(CROSS_PROCESS) <= set(ca.QUICK), 'the tests where a second program uses the memory mid-call'
    assert not set(NOT_WHAT_DIFFERS) & set(ca.QUICK)
    for test, area, what in ca.QUICK_CHECKS:
        assert area in ca.QUICK_AREAS and what and what[0].islower() and not what.endswith('.'), test
        assert '—' not in what
    assert {area for _, area, _ in ca.QUICK_CHECKS} == set(ca.QUICK_AREAS), 'every area named is checked'
    assert [area for test, area, _ in ca.QUICK_CHECKS if test in CROSS_PROCESS] == ['two programs using the memory at once'] * 5
    # What Setup shows while the check runs, and the report's scope, name exactly these areas
    assert engine.QUICK_CHECK_AREAS == ca.QUICK_AREAS
    assert all(area in ca.QUICK_SCOPE for area in ca.QUICK_AREAS) and '22 of the 166' in ca.QUICK_SCOPE
    assert 'file locking' not in ca.QUICK_SCOPE


def test_setup_says_what_the_quick_check_covers(loc, monkeypatch):
    import pmsetup.engine as module
    (loc.release / 'python').mkdir(parents=True); (loc.release / 'python' / 'runtime.py').write_text('runtime')
    (loc.release / 'app').mkdir(parents=True); (loc.release / 'app' / 'core_acceptance.py').write_text('runner')
    manifest = {'payloads': {loc.platform_key: {'sha256': 'a' * 64, 'root': 'ENGINE'}}, 'engine_acceptance_methods': 166}
    lines = []
    setup = module.Engine(loc, emit=lambda *a: lines.append(a))
    monkeypatch.setattr(setup, 'manifest', lambda: manifest)

    def run_check(loc, package, evidence, *, quick, total, emit, cancel, stage='tests', popen=None):
        evidence.mkdir(parents=True, exist_ok=True)
        report = {'successful': True, 'methods': total, 'expected_methods': total, 'failure_reports': 0,
                  'error_reports': 0, 'skipped': 0, 'mode': 'quick'}
        write_json(evidence / 'RESULT.json', report)
        return report, 0
    monkeypatch.setattr(module, 'run_check', run_check)
    setup.acceptance(loc.release / 'package' / 'ENGINE')
    said = next(str(line[1]) for line in lines if 'Checking how Project Memory works' in str(line[1]))
    assert ('(storage, folder permissions, two programs using the memory at once, hooks, starting its own programs '
            'and local search)') in said and 'file locking' not in said
    assert lines[-1][1] == '22 acceptance tests passed'


class Child:
    """Stands in for core_acceptance's group and re-check processes."""
    launched = []
    fails_first = []          # ids that fail under the parallel load
    fails_again = []          # ids that fail again on their own
    timed_out = []

    def __init__(self, args, stdout=None, stderr=None):
        self.args = [str(a) for a in args]
        Child.launched.append(self.args)
        out = Path(self.args[self.args.index('--evidence') + 1])
        if '--recheck-ids' in self.args:
            ids = json.loads(Path(self.args[self.args.index('--recheck-ids') + 1]).read_text())
            failed = [test for test in ids if test in Child.fails_again]
        else:
            shard, shards = int(self.args[self.args.index('--shard') + 1]), int(self.args[self.args.index('--shards') + 1])
            ids = [test for i, test in enumerate(ca.QUICK) if i % shards == shard]
            failed = [test for test in ids if test in Child.fails_first]
        result = {'methods': len(ids), 'expected_methods': len(ids), 'failure_reports': len(failed), 'error_reports': 0,
                  'skipped': 0, 'successful': not failed, 'selected_test_ids': ids, 'failed_test_ids': failed,
                  'timed_out_test_ids': [test for test in failed if test in Child.timed_out], 'elapsed_seconds': 1.0}
        self.returncode = 1 if failed else 0
        (out / 'RESULT.json').write_text(json.dumps(result))
        (out / 'progress.json').write_text(json.dumps({'completed': len(ids), 'total': len(ids)}))

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode

    def terminate(self):
        pass


def quick_run(tmp_path, monkeypatch, *, first=(), again=(), timed_out=()):
    Child.launched, Child.fails_first, Child.fails_again, Child.timed_out = [], list(first), list(again), list(timed_out)
    monkeypatch.setattr(os, 'environ', dict(os.environ))
    monkeypatch.setattr(ca, 'subprocess', SimpleNamespace(Popen=Child, STDOUT=subprocess.STDOUT,
                                                         TimeoutExpired=subprocess.TimeoutExpired))
    monkeypatch.setattr(ca, 'candidate_version', lambda root: ENGINE_VERSION)
    monkeypatch.setattr(ca.os, 'cpu_count', lambda: 4)
    evidence = tmp_path / 'evidence'
    monkeypatch.setattr(sys, 'argv', ['core_acceptance.py', '--candidate', str(tmp_path), '--evidence', str(evidence),
                                      '--quick'])
    code = ca.main()
    return code, json.loads((evidence / 'RESULT.json').read_text())


def test_quick_mode_gives_a_failed_test_one_more_try_on_its_own(tmp_path, monkeypatch):
    shaky = CROSS_PROCESS[3]
    code, report = quick_run(tmp_path, monkeypatch, first=[shaky])
    rerun = [args for args in Child.launched if '--recheck-ids' in args]
    assert len(Child.launched) == 5 and len(rerun) == 1 and '--quick' in rerun[0], 'the same second chance as the full check'
    assert rerun[0][rerun[0].index('--shards') + 1] == '1', 'alone, not beside three other groups'
    assert code == 0 and report['successful'] is True and report['mode'] == 'quick' and report['methods'] == 22
    assert report['first_pass']['failed_test_ids'] == [shaky] and report['recheck']['successful'] is True
    assert report['failed_test_ids'] == [] and report['failed_checks'] == []


def test_a_test_that_fails_again_is_named_in_plain_words(tmp_path, monkeypatch):
    from pmsetup.engine import acceptance_failure
    broken = 'test_v621_upgrade.UpgradeTests.test_paired_online_backups_preserve_all_rows_vectors_ids_and_configuration'
    code, report = quick_run(tmp_path, monkeypatch, first=[broken], again=[broken])
    assert code == 1 and report['successful'] is False and report['failed_test_ids'] == [broken]
    assert report['failed_checks'] == [{'test': broken, 'area': 'storage', 'timed_out': False,
                                        'what': 'backups of both stores keep every note, search vector and setting'}]
    message, remedy = acceptance_failure(dict(report, elapsed_seconds=41.0))
    assert message == ('1 of 22 engine tests did not pass (the check took 41 seconds). What did not pass: storage '
                       '(backups of both stores keep every note, search vector and setting).')
    assert 'slow or busy' not in remedy and remedy.startswith('Click Retry once.')
    assert remedy.endswith('The selected integrations have not been changed.')


def test_a_slow_computer_is_blamed_only_for_a_time_out():
    from pmsetup.engine import acceptance_failure, took_text
    assert [took_text(s) for s in (0.4, 1, 41, 89, 90, 150, 1500)] == [
        '1 second', '1 second', '41 seconds', '89 seconds', '2 minutes', '2 minutes', '25 minutes']
    assert took_text(60) == '60 seconds' and took_text(95) == '2 minutes'
    base = {'failure_reports': 1, 'error_reports': 0, 'methods': 22, 'successful': False, 'mode': 'quick'}
    check = {'test': 't', 'area': 'hooks', 'what': 'a hook in a restarted program finds its saved route'}
    plain, remedy = acceptance_failure(dict(base, elapsed_seconds=60.0, failed_checks=[dict(check, timed_out=False)]))
    assert '(the check took 60 seconds)' in plain and '1 minutes' not in plain
    assert 'hooks (a hook in a restarted program finds its saved route)' in plain and 'slow or busy' not in remedy
    slow_message, slow = acceptance_failure(dict(base, elapsed_seconds=200.0, failed_checks=[dict(check, timed_out=True)]))
    assert '(the check took 3 minutes)' in slow_message
    assert slow.startswith('A test ran out of time. This usually means the computer was slow or busy')
    _, late = acceptance_failure(dict(base, elapsed_seconds=1600.0, failed_checks=[dict(check, timed_out=False)]))
    assert late.startswith('That was too long for the automatic re-check of failed tests.') and 'slow or busy' in late
    bare, remedy = acceptance_failure({})
    assert bare == 'The required engine tests did not pass.' and 'slow or busy' not in remedy
    for text in (plain, remedy, slow, late):
        assert '—' not in text


def test_the_re_run_that_ran_out_of_time_counts_as_a_time_out():
    reports = [{'methods': 6, 'expected_methods': 6, 'selected_test_ids': ca.QUICK[i::4], 'failed_test_ids': [],
                'skipped': 0, 'process_exit': 0} for i in range(4)]
    report = {'expected_methods': 22, 'methods': 22, 'failure_reports': 1, 'error_reports': 0, 'skipped': 0,
              'successful': False, 'mode': 'quick'}
    merged = ca.merge_recheck(report, reports, [ca.QUICK[2]], {}, None)        # no result: stopped at its time limit
    assert merged['successful'] is False and merged['failed_test_ids'] == [ca.QUICK[2]]
    assert merged['failed_checks'][0]['timed_out'] is True and merged['failed_checks'][0]['area'] == 'storage'
    assert ca.describe_failed(['other.Tests.test_x']) == [{'test': 'other.Tests.test_x', 'area': None, 'what': None,
                                                           'timed_out': False}]


@pytest.mark.skipif(sys.platform == 'win32', reason='the group process asks Windows for the account folder of a real engine tree')
def test_a_group_tells_a_time_out_from_any_other_failure(tmp_path, monkeypatch):
    root = tmp_path / 'candidate'; (root / 'release-tests').mkdir(parents=True)
    (root / 'release-tests' / 'pm_fix_sample_tests.py').write_text(
        'import subprocess, unittest\n'
        'class Sample(unittest.TestCase):\n'
        '    def test_fine(self): pass\n'
        '    def test_ran_out_of_time(self): raise TimeoutError("no answer")\n'
        '    def test_child_ran_out_of_time(self):\n'
        '        with self.subTest(profile="one"): raise subprocess.TimeoutExpired(["x"], 25)\n'
        '    def test_wrong_answer(self): self.assertEqual("STORAGE_BUSY", "ok")\n')
    monkeypatch.setattr(ca, 'CLASSES', ['pm_fix_sample_tests.Sample'])
    monkeypatch.setattr(ca, 'EXPECTED', 4)
    monkeypatch.setattr(sys, 'path', list(sys.path))
    evidence = tmp_path / 'group'; evidence.mkdir()
    args = SimpleNamespace(quick=False, recheck_ids=None, shards=1, shard=0, cancel_file=None)
    assert ca.child(args, root, evidence) == 1
    report = json.loads((evidence / 'RESULT.json').read_text())
    name = 'pm_fix_sample_tests.Sample.'
    assert report['failed_test_ids'] == [name + 'test_child_ran_out_of_time', name + 'test_ran_out_of_time',
                                         name + 'test_wrong_answer']
    assert report['timed_out_test_ids'] == [name + 'test_child_ran_out_of_time', name + 'test_ran_out_of_time'], \
        'by the kind of error, never by a word in the test'
    sys.modules.pop('pm_fix_sample_tests', None)


# ── the graphics card advice ─────────────────────────────────────────────────────────────────────────────

def test_the_driver_number_is_read_the_way_windows_writes_it():
    assert sm.nvidia_driver('31.0.15.3179') == '531.79'
    assert sm.nvidia_driver('32.0.15.6094') == '560.94'
    assert sm.nvidia_driver('32.0.16.120') == '601.20', 'a last part with fewer than four digits'
    assert sm.nvidia_driver('31.0.15.3623') == '536.23' and sm.nvidia_driver('27.21.14.5671') == '456.71'
    assert sm.nvidia_driver('9.18.13.697') == '306.97' and sm.nvidia_driver('32.0.16.5') == '600.05'
    for odd in ('n/a', None, '', '32.0.16', '32.0.16.12345', '32.0.x.120', '1.2.3.4.5'):
        assert sm.nvidia_driver(odd) is None, odd


def on_processor(model, size):
    return lambda endpoint, route, payload=None, timeout=5: {'models': [{'name': model, 'size': size, 'size_vram': 0}]}


def card(name, driver, memory):
    return {'name': name, 'maker': 'NVIDIA', 'driver_version': driver, 'nvidia_driver': sm.nvidia_driver(driver),
            'memory_bytes': memory, 'nvidia': True}


def test_a_card_listed_at_the_four_gigabyte_cap_is_never_called_too_small():
    capped = 4293918720                                   # what Windows lists for a 12 GB card
    big = sm.placement_check('http://x', 'qwen3-embedding:4b', system='Windows',
                             cards=[card('NVIDIA GeForce RTX 3060', '32.0.15.6094', capped)],
                             request=on_processor('qwen3-embedding:4b', int(4.4 * GB)))
    assert 'does not fit' not in big['detail'] and 'more graphics memory' not in big['detail']
    assert '4.0 GB' not in big['detail']
    assert 'is not using it' in big['detail'] and 'ollama-runtime.log' in big['detail']
    for size in (capped, 4 * GB, 4 * GB - 1, sm.ADAPTER_RAM_CAP):
        row = sm.placement_check('http://x', 'qwen3-embedding:4b', system='Windows',
                                 cards=[card('NVIDIA GeForce RTX 3060', '32.0.15.6094', size)],
                                 request=on_processor('qwen3-embedding:4b', int(4.4 * GB)))
        assert 'does not fit' not in row['detail'] and 'more graphics memory' not in row['detail'], size
    small = sm.placement_check('http://x', 'qwen3-embedding:4b', system='Windows',
                               cards=[card('NVIDIA GeForce GT 1030', '32.0.15.6094', 2 * GB)],
                               request=on_processor('qwen3-embedding:4b', int(4.4 * GB)))
    assert 'NVIDIA GeForce GT 1030, 2.0 GB' in small['detail'], 'a card known to be small'
    assert 'needs more graphics memory than the card has (4.4 GB while loaded)' in small['detail']
    assert 'Closing apps' not in small['detail'], 'no advice that could not help'


def test_a_new_driver_is_not_called_too_old_and_the_biggest_card_is_the_one_judged():
    new = sm.placement_check('http://x', MODEL, system='Windows', request=on_processor(MODEL, int(1.2 * GB)),
                             cards=[card('NVIDIA GeForce RTX 4070', '32.0.16.120', 4293918720)])
    assert 'older than' not in new['detail'] and 'driver 601.20' in new['detail']
    two = [card('NVIDIA GeForce GT 710', '27.21.14.5671', 2 * GB), card('NVIDIA GeForce RTX 3060', '32.0.15.6094', 4293918720)]
    row = sm.placement_check('http://x', MODEL, system='Windows', cards=two, request=on_processor(MODEL, int(1.2 * GB)))
    assert 'NVIDIA GeForce RTX 3060' in row['detail'] and 'GT 710' not in row['detail']
    assert 'older than' not in row['detail'], 'the small old card is not the one the search service would use'
    assert [c['name'] for c in row['graphics_cards']] == ['NVIDIA GeForce GT 710', 'NVIDIA GeForce RTX 3060']
    old = sm.placement_check('http://x', MODEL, system='Windows', cards=two[:1], request=on_processor(MODEL, int(1.2 * GB)))
    assert 'its driver (456.71) is older than the local search service needs (531 or newer)' in old['detail']


def test_powershell_gets_no_input_and_a_byte_order_mark_is_no_problem():
    calls = []

    def runner(command, **kwargs):
        calls.append(kwargs)
        return SimpleNamespace(returncode=0, stdout='﻿[{"Name":"NVIDIA GeForce GTX 1650","AdapterCompatibility":'
                               '"NVIDIA","DriverVersion":"31.0.15.3179","AdapterRAM":4293918720}]\r\n')
    cards = sm.graphics_cards(system='Windows', runner=runner)
    assert calls[0]['stdin'] is subprocess.DEVNULL and calls[0]['timeout'] == 20
    assert [(c['name'], c['nvidia_driver']) for c in cards] == [('NVIDIA GeForce GTX 1650', '531.79')]


def test_the_card_list_is_read_once_per_setup_session(monkeypatch):
    runs = []

    def runner(command, **kwargs):
        runs.append(command)
        return SimpleNamespace(returncode=0, stdout=json.dumps(
            [{'Name': 'NVIDIA GeForce GT 1030', 'AdapterCompatibility': 'NVIDIA', 'DriverVersion': '27.21.14.5671',
              'AdapterRAM': 2 * GB}]))
    monkeypatch.setattr(sm, '_SESSION_CARDS', {})
    monkeypatch.setattr(sm.subprocess, 'run', runner)
    for _ in range(3):                                    # Diagnostics opened three times, the model on the processor
        row = sm.placement_check('http://x', MODEL, system='Windows', request=on_processor(MODEL, int(1.2 * GB)))
        assert 'its driver (456.71) is older' in row['detail']
    assert len(runs) == 1, 'PowerShell is started once, not at every Diagnostics open'
    first = sm.session_graphics_cards(system='Windows')
    first[0]['name'] = 'changed by a caller'
    assert sm.session_graphics_cards(system='Windows')[0]['name'] == 'NVIDIA GeForce GT 1030' and len(runs) == 1
    assert sm.session_graphics_cards(system='Darwin') == [] and len(runs) == 1, 'Windows only'
    monkeypatch.setattr(sm, '_SESSION_CARDS', {})
    sm.placement_check('http://x', MODEL, system='Windows', cards=[],
                       request=lambda e, r, p=None, timeout=5: {'models': [{'name': MODEL, 'size': 10, 'size_vram': 10}]})
    assert len(runs) == 1, 'and not at all while the model runs on the graphics card'


# ── the full check ───────────────────────────────────────────────────────────────────────────────────────

FAILED = 'test_native_confirmation_wait.NativeWaitTests.test_processing_after_form_still_has_original_deadline'


def full_check_folder(loc, report, *, stopped=False, log=None, name='full-check-20261110-101500-abcd1234'):
    folder = loc.data / 'diagnostics' / name
    (folder / 'group-0').mkdir(parents=True)
    (folder / 'RESULT.json').write_text(json.dumps(report))
    if stopped:
        (folder / 'cancel-requested').touch()
    if log:
        (folder / 'group-0' / 'tests.log').write_text(log)
    return folder


def test_a_full_check_the_person_stopped_says_so(loc):
    from pmsetup.engine import full_check_summary, last_full_check
    report = {'expected_methods': 166, 'methods': 37, 'failure_reports': 0, 'error_reports': 0, 'skipped': 0,
              'successful': False, 'elapsed_seconds': 12.3}
    full_check_folder(loc, report, stopped=True)
    summary = last_full_check(loc.data)
    assert summary['status'] == 'stopped'
    assert summary['line'] == 'You stopped the full check after 37 of 166 engine tests (it took 12 s). The ones that ran passed.'
    assert 'did not finish' not in summary['line'] and 'attention' not in summary['status']
    failed = full_check_summary(dict(report, failure_reports=2, failed_test_ids=[FAILED, 'a.B.test_c']), 1, 'x', 166,
                                stopped=True)
    assert failed['line'].endswith('2 of those did not pass: Save report… names them.') and failed['status'] == 'stopped'
    # A check that broke off by itself still needs attention
    assert full_check_summary(report, 1, 'x', 166)['status'] == 'needs_attention'


def test_the_saved_report_names_the_tests_that_did_not_pass(loc):
    from pmsetup.engine import Engine, failed_test_names
    write_json(loc.state_file, {'format': 2, 'product_version': VERSION, 'integrations': {}, 'files': {}, 'hooks': {}})
    report = {'expected_methods': 166, 'methods': 166, 'failure_reports': 1, 'error_reports': 0, 'skipped': 0,
              'successful': False, 'elapsed_seconds': 1234.5, 'failed_test_ids': [FAILED],
              'first_pass': {'failure_reports': 1, 'error_reports': 0, 'failed_test_ids': [FAILED]},
              'recheck': {'test_ids': [FAILED], 'methods': 1, 'failure_reports': 1, 'successful': False}}
    folder = full_check_folder(loc, report, log='FAIL: ' + FAILED + '\nAssertionError: STORAGE_BUSY\nFAILED (failures=1)\n')
    saved = Engine(loc).diagnostics(test_search=False)
    row = next(c for c in json.loads(saved)['checks'] if c['component'] == 'Full engine check')
    assert row['status'] == 'needs_attention' and row['failed_tests'] == [FAILED]
    assert row['detail'] == ('Full check: 1 of 166 engine tests did not pass (it took 20 min 34 s). Keep the report: '
                             'Save report… names them.')
    excerpts = json.loads(saved)['full_check_log_excerpts']
    assert excerpts[0]['file'] == 'group-0/tests.log' and 'AssertionError: STORAGE_BUSY' in excerpts[0]['tail']
    # A report from before the list was kept: the re-run's list, else the first pass's, else each group's own file
    older = {key: value for key, value in report.items() if key != 'failed_test_ids'}
    assert failed_test_names(older) == [FAILED]
    assert failed_test_names({'first_pass': {'failed_test_ids': ['a.B.test_c']}}) == ['a.B.test_c']
    (folder / 'group-0' / 'RESULT.json').write_text(json.dumps({'failed_test_ids': ['x.Y.test_z']}))
    assert failed_test_names({'failure_reports': 1}, folder) == ['x.Y.test_z']
    assert failed_test_names({}) == [] and failed_test_names(None, folder / 'missing') == []


@pytest.fixture
def app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def pump(app, seconds=0.2):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents(); time.sleep(0.01)


@pytest.fixture
def checking(loc, app, monkeypatch):
    """A window whose full check is a stand-in that runs until the test lets it go (or it is stopped)."""
    from pmsetup import gui
    monkeypatch.setenv('PROJECT_MEMORY_WATCH', '0')
    release, said, ran = threading.Event(), [], []

    def full_check(self, emit=None, cancel=None):
        emit('full_check', 'Completed 3 of 166 engine tests', 2)
        while not release.is_set() and not cancel.is_set():
            time.sleep(0.02)
        if cancel.is_set():
            raise Cancelled()
        return {'status': 'passed', 'line': 'Full check passed: 166 of 166 engine tests (it took 2 s).'}

    def install(self, selected, *, semantic=True):
        ran.append('install')
        return self.state
    monkeypatch.setattr(gui.Engine, 'full_check', full_check)
    monkeypatch.setattr(gui.Engine, 'install', install)
    monkeypatch.setattr(gui.QMessageBox, 'information', lambda *a, **k: said.append((a[1], a[2])))
    win = gui.SetupWindow(loc, hosts=[Host('codex', 'Codex', True)], auto_hook_check=False)
    win.project_job.wait(5000); pump(app)
    yield SimpleNamespace(win=win, gui=gui, release=release, said=said, ran=ran)
    release.set()
    for job in (win.full_check_job, win.job, win.project_job):
        if job is not None:
            job.wait(10000)
    pump(app, 0.3)
    win.close(); pump(app)


def waiting_notes(loc, name='Tide'):
    """A project on this version with notes still to prepare (a plan left for its background step)."""
    folder = loc.home / 'Projects' / name
    plan = folder / 'project_memory' / 'runtime' / 'background'
    plan.mkdir(parents=True)
    (folder / 'project_memory' / 'memory.sqlite').write_bytes(b'')
    (folder / 'project_memory' / 'RELEASE-SCOPE.json').write_text(json.dumps({'release_version': ENGINE_VERSION}))
    (plan / 'search-vectors-plan.json').write_text(json.dumps({'format': 1, 'action': 'prepare', 'model': MODEL,
                                                                'ready': 10, 'records': 100}))
    return folder


def test_install_and_finish_now_wait_while_the_full_check_runs(loc, app, checking):
    win, gui = checking.win, checking.gui
    win.extra_projects.append(str(waiting_notes(loc)))
    win.refresh_projects(); win.project_job.wait(5000); pump(app)
    card = win.search_card_choose
    assert win.next_button.isEnabled() and card.finish_button.isEnabled() and not card.isHidden()
    win.toggle_full_check(); pump(app, 0.3)
    assert win.full_check_job.isRunning() and win.full_check_button.text() == 'Stop the full check'
    # Off, with a plain reason, on the button and beside it
    assert not win.next_button.isEnabled() and win.next_button.toolTip() == gui.FULL_CHECK_BUSY
    assert win.project_count.text() == gui.FULL_CHECK_BUSY
    assert not card.finish_button.isEnabled() and card.finish_button.toolTip() == gui.FULL_CHECK_BUSY
    assert card.note.text() == gui.FULL_CHECK_BUSY and 'full check is running' in gui.FULL_CHECK_BUSY
    # And every other way in says the same instead of starting
    win.selected = ['codex']; win.selected_projects = []; win.semantic.setChecked(False)
    win.start_install(); win.retry_install(); win.finish_search_now(); pump(app)
    assert checking.ran == [] and win.job is None and win.search_job is None
    assert checking.said == [('The full check is running', gui.FULL_CHECK_BUSY)] * 3
    # A refreshed list does not switch Install / update back on meanwhile
    win.refresh_projects(); win.project_job.wait(5000); pump(app)
    assert not win.next_button.isEnabled()
    checking.release.set(); win.full_check_job.wait(10000); pump(app, 0.3)
    assert win.full_check_button.text() == 'Run the full check'
    assert win.next_button.isEnabled() and win.next_button.toolTip() != gui.FULL_CHECK_BUSY
    assert win.project_count.text() != gui.FULL_CHECK_BUSY
    assert card.finish_button.isEnabled() and card.finish_button.toolTip() != gui.FULL_CHECK_BUSY
    assert card.note.isHidden() or card.note.text() != gui.FULL_CHECK_BUSY


def test_the_full_check_cannot_start_while_a_run_or_finish_now_is_on(loc, app, checking):
    win, gui = checking.win, checking.gui
    gate = threading.Event()
    for name in ('job', 'search_job'):
        busy = gui.Job(lambda emit, cancel: gate.wait(10), win)
        setattr(win, name, busy); busy.start()
        win.toggle_full_check(); pump(app)
        assert win.full_check_job is None, name
        assert win.full_check_note.text().startswith('Setup is busy with another step, a check or Finish now.')
        assert win.full_check_button.text() == 'Run the full check'
        gate.set(); busy.wait(5000); gate.clear(); setattr(win, name, None)
    win.toggle_full_check(); pump(app, 0.2)
    assert win.full_check_job is not None and win.full_check_job.isRunning()


def test_a_check_the_person_stopped_says_they_stopped_it(loc, app, checking):
    win = checking.win
    win.toggle_full_check(); pump(app, 0.2)
    full_check_folder(loc, {'expected_methods': 166, 'methods': 37, 'failure_reports': 0, 'error_reports': 0,
                            'skipped': 0, 'successful': False, 'elapsed_seconds': 12.3}, stopped=True)
    win.toggle_full_check()                                  # Stop the full check
    assert win.full_check_note.text() == 'Stopping after the test in hand…'
    win.full_check_job.wait(10000); pump(app, 0.3)
    assert win.full_check_note.text() == ('You stopped the full check after 37 of 166 engine tests (it took 12 s). The '
                                          'ones that ran passed.')
    from pmsetup.engine import Engine
    write_json(loc.state_file, {'format': 2, 'product_version': VERSION, 'integrations': {}, 'files': {}, 'hooks': {}})
    win.display_diagnostics(Engine(loc).diagnostics(test_search=False))
    text = win.diagnostic_text.toPlainText()
    assert 'Full engine check: Stopped\nYou stopped the full check after 37 of 166 engine tests' in text
    assert 'Needs attention' not in text.split('Full engine check:')[1].split('\n\n')[0]


def test_diagnostics_lists_the_tests_that_did_not_pass(loc, app, checking):
    win = checking.win
    row = {'component': 'Full engine check', 'status': 'needs_attention', 'failed_tests': [FAILED, 'a.B.test_other'],
           'detail': 'Full check: 2 of 166 engine tests did not pass (it took 20 min 34 s). Keep the report: Save report… names them.'}
    win.display_diagnostics(json.dumps({'checks': [row]}))
    assert ('Did not pass: test_processing_after_form_still_has_original_deadline, test_other.'
            in win.diagnostic_text.toPlainText())


def test_closing_setup_says_it_is_stopping_the_full_check(loc, app, checking):
    win = checking.win
    footer = win.footer.text()
    win.show(); pump(app)
    win.toggle_full_check(); pump(app, 0.2)
    job, seen = win.full_check_job, []
    wait = job.wait
    job.wait = lambda ms=None: (seen.append((win.full_check_note.text(), win.footer.text(),
                                             win.full_check_button.isEnabled())), wait(ms))[1]
    win.close()
    said = 'Stopping the full check: the test in hand finishes first, then Setup closes.'
    assert seen and seen[0] == (said, said, False), 'said before the wait, where the person is looking'
    assert win.footer.text() == footer and not win.isVisible(), 'the check stopped in time: Setup closed'
