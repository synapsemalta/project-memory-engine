# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Retained regression methods plus 6.4.2 read-only search and human-wait tests, in isolated bounded process groups.

The full check (the default: the test machines run it for every release) runs all 166. 7.8.0: --quick runs the
QUICK list, the tests of what can differ from one computer to another; Setup's install check uses it."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

EXPECTED = 166
WINDOWS_REPLACE_RETRY_SECONDS = 2.0
TEST_ROOT_REMOVAL_SECONDS = 30.0

# 7.8.0: the quick check Setup runs while installing (--quick). The engine's behaviour is the same on every computer
# and the full 166 run on the Mac and Windows test machines for every release; what differs from one computer to
# another is its disk and file system, folder permissions, what happens when two programs use the memory at once,
# how hooks and Project Memory's own programs start, and local search. These are the retained tests that exercise
# exactly those, in disposable projects like the full check (each one also creates and migrates a real store in this
# computer's private test folder, so the storage code's folder and permission checks run on every call).
# Each row: the test, the area it checks (one of QUICK_AREAS, the words Setup shows while the check runs) and what it
# checks in plain words (Setup names it when the test does not pass).
# Not here, on purpose: tests of the engine's own rules (a claim's row, a revision compare-and-swap, the wording of a
# notice: the same on every computer) and tests whose only risk is a fixed short time budget (a one-second wait can
# run out on a slow PC with nothing wrong).
# The order spreads the time over four groups: the longest test (the private environment) shares its group with the
# five shortest.
QUICK_AREAS = ('storage', 'folder permissions', 'two programs using the memory at once', 'hooks',
               'starting its own programs', 'local search')
QUICK_CHECKS = [
    ('test_v621_upgrade.UpgradeTests.test_fresh_private_mcp_environment_has_its_required_runtime',
     'starting its own programs', "a project's own Python environment is built inside its folder and starts"),
    ('test_v620_m2_recovery_05b.Recovery05BTests.test_input_and_external_callbacks_run_without_database_or_owner_guards',
     'two programs using the memory at once', 'a second program reads the memory while a check is in hand'),
    ('test_v620_m2_promotion_services.PromotionServiceTests.test_promotion_failure_rolls_back_index_and_business_and_action_together',
     'storage', 'a save that fails leaves nothing behind in either store or the index'),
    ('test_v621_upgrade.UpgradeTests.test_native_protocol_startup_survives_missing_or_ascii_stderr',
     'starting its own programs', 'the memory connection starts with no error stream, or a plain one'),
    ('test_saved_search.SavedSearchTests.test_saved_recall_needs_no_form_or_mutation_context',
     'local search', 'saved notes are found by keywords'),
    ('test_recovery_631.DurableRoundTrip.test_working_to_permanent_promotion_receipt_jobs_and_fresh_process_retrieval',
     'storage', 'a checkpoint becomes a saved note and a new program finds it'),
    ('test_v621_upgrade.UpgradeTests.test_interrupted_helper_install_resumes_same_archive_without_replacing_databases',
     'folder permissions', "a project's helper files are put in place again after an interrupted install"),
    ('test_native_confirmation_wait.NativeWaitTests.test_new_input_during_longer_form_wait_still_blocks',
     'two programs using the memory at once', 'a second program adds a message while a wait is in hand'),
    ('test_saved_search.SavedSearchTests.test_exact_saved_record_can_be_retrieved_without_a_ticket',
     'local search', 'a saved note is read back exactly'),
    ('test_recovery_631.RecoveryDetails.test_changed_checkpoint_before_registration_refuses_a_stale_prepared_view',
     'two programs using the memory at once', 'a second program saves a checkpoint in the middle of a read'),
    ('test_v621_upgrade.UpgradeTests.test_paired_online_backups_preserve_all_rows_vectors_ids_and_configuration',
     'storage', 'backups of both stores keep every note, search vector and setting'),
    ('test_v620_m2_recovery_05b.Recovery05BTests.test_new_notice_during_input_callback_discards_preflight_snapshot',
     'two programs using the memory at once', 'a second program adds a message in the middle of a check'),
    ('test_saved_search.SavedSearchTests.test_vector_retrieval_runs_without_confirmation_or_new_task',
     'local search', 'search by meaning runs over a store on this computer'),
    ('test_current_input_boundary.CurrentInputBoundaryTests.test_cli_recovery_returns_without_terminal_input_or_store_changes',
     'starting its own programs', "the engine's own command starts and answers without a terminal"),
    ('test_hook_event_identity.HookIdentityTests.test_new_checkpoint_is_observed_by_next_tool_in_same_turn',
     'hooks', "a checkpoint saved in a chat is seen by the next tool call's hook"),
    ('test_recovery_631.DurableRoundTrip.test_durable_commit_receipt_jobs_and_fresh_process_retrieval',
     'storage', 'a save and its follow-up jobs are found again by a new program'),
    ('test_v621_native_binding.BindingTests.test_binding_publication_failure_rolls_back_and_identical_retry_recovers',
     'storage', 'a file that cannot be written is rolled back, and the same save then works'),
    ('test_hook_event_identity.HookIdentityTests.test_distinct_tool_calls_in_one_turn_advance_counter',
     'hooks', 'each tool call in a turn gets its own hook record'),
    ('test_v620_m2_full_recovery.FullRecoveryTests.test_payload_three_checkpoint_preserves_exact_request_tuple_and_replay',
     'storage', 'a checkpoint is saved to the working store and read back exactly'),
    ('test_v620_m2_recovery_05b.Recovery05BTests.test_new_notice_during_external_callback_cannot_leave_ready_evidence',
     'two programs using the memory at once', 'a second program adds a message while outside evidence is checked'),
    ('test_v621_native_binding.BindingTests.test_fresh_binding_survives_new_process_and_exact_retry',
     'starting its own programs', 'a chat link made here is the same in a new program'),
    ('test_v621_native_binding.BindingTests.test_restarted_process_hook_resolves_persisted_route',
     'hooks', 'a hook in a restarted program finds its saved route'),
]
QUICK = [row[0] for row in QUICK_CHECKS]
QUICK_EXPECTED = 22


def describe_failed(ids, timed_out=()):
    """The tests that did not pass, for the report: [{'test', 'area', 'what', 'timed_out'}]. `area` and `what` are
    the quick check's own plain words for the test (None for a test outside the quick list); `timed_out` says the
    test ran out of time, which is the one failure a slow or busy computer explains."""
    why = {row[0]: row for row in QUICK_CHECKS}
    slow = set(timed_out or ())
    return [{'test': test, 'area': why[test][1] if test in why else None, 'what': why[test][2] if test in why else None,
             'timed_out': test in slow} for test in ids]


def candidate_version(root):
    value=json.loads((root/'RELEASE-SCOPE.json').read_bytes()).get('release_version')
    if not isinstance(value,str) or not re.fullmatch(r'\d+\.\d+\.\d+',value):
        raise ValueError('The tested candidate must declare its exact engine version.')
    return value
CLASSES = ['test_hook_event_identity.HookIdentityTests', 'test_native_confirmation_wait.NativeWaitTests', 'test_saved_search.SavedSearchTests', 'test_v621_native_binding.BindingTests', 'test_v621_host_input.HostInputTests', 'test_v621_mcp_input.MCPInputTests',
           'test_current_input_boundary.CurrentInputBoundaryTests', 'test_v620_m2_full_recovery.FullRecoveryTests',
           'test_v620_m2_recovery_05b.Recovery05BTests', 'test_v621_upgrade.UpgradeTests', 'test_recovery_631.RecoveryDetails', 'test_recovery_631.NativeDiagnostics', 'test_recovery_631.DurableRoundTrip', 'test_v620_m2_promotion_services.PromotionServiceTests']


def private_test_name():
    # Bare UUID hex can contain 13–19 consecutive digits and legitimately trip
    # the engine's financial-data path filter. Keep the same 128 random bits,
    # encoded as letters. Do not weaken the engine's privacy checks for tests.
    return 'ProjectMemorySetupTests-' + uuid.uuid4().hex.translate(str.maketrans('0123456789abcdef','abcdefghijklmnop'))


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.' + uuid.uuid4().hex)
    try:
        tmp.write_text(json.dumps(value, indent=2), encoding='utf-8')
        deadline = time.monotonic() + WINDOWS_REPLACE_RETRY_SECONDS
        while True:
            try:
                os.replace(tmp, path)
                return
            except PermissionError as error:
                # Windows cannot replace an open destination unless every reader
                # shares delete access. The parent's brief progress read can
                # overlap this atomic publication. Retry that bounded contention;
                # permanent denial remains an error and never becomes a pass.
                if getattr(error, 'winerror', None) not in (5, 32, 33) or time.monotonic() >= deadline:
                    raise
                time.sleep(.02)
    finally:
        if tmp.exists():
            tmp.unlink()


def flatten(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from flatten(item)
        else:
            yield item


def quick_inventory(all_tests):
    """The quick check's tests, in QUICK's order, from the complete packaged inventory. Every name must be a current
    inventory method, each once, and the count fixed: a renamed or missing test fails the check, never shrinks it."""
    by_id = {test.id(): test for test in all_tests}
    if len(QUICK) != QUICK_EXPECTED or len(set(QUICK)) != QUICK_EXPECTED or not set(QUICK) <= set(by_id):
        raise RuntimeError('The quick check names tests that are not in the packaged inventory; review it before release.')
    return [by_id[name] for name in QUICK]


def remove_test_root(path, seconds=TEST_ROOT_REMOVAL_SECONDS):
    """Remove this group's private test folder; Windows may hold files briefly after a test.

    6.6.5 Windows build 3 (W8): the folders used to stay in the person's home folder.
    Only a folder this run created, named by private_test_name(), is ever removed.
    """
    path = Path(path)
    if not path.name.startswith('ProjectMemorySetupTests-') or path.is_symlink():
        return False

    def writable(function, name, *_):
        # Tests may leave read-only files; make them writable and try once more.
        try:
            os.chmod(name, stat.S_IWRITE | stat.S_IREAD)
            function(name)
        except OSError:
            pass

    deadline = time.monotonic() + seconds
    while True:
        if path.exists():
            if sys.version_info >= (3, 12):
                shutil.rmtree(path, onexc=writable)
            else:
                shutil.rmtree(path, onerror=writable)
        if not path.exists():
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(.5)


def child(a, root, evidence):
    sys.path.insert(0, str(root / 'release-tests'))
    test_root = None
    if sys.platform == 'win32':
        spec = importlib.util.spec_from_file_location('pm_setup_fs', root / 'codex-skills-folder/project-memory/scripts/memory_v62_fs.py')
        fs = importlib.util.module_from_spec(spec); spec.loader.exec_module(fs)
        import winreg
        keyname = r'SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList' + chr(92) + fs._api().sid
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, keyname) as key:
            profile = Path(winreg.QueryValueEx(key, 'ProfileImagePath')[0])
        test_root = fs.private_directory(profile / private_test_name())
        tempfile.tempdir = str(test_root)
    all_tests = list(flatten(unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromName(name) for name in CLASSES)))
    if len(all_tests) != EXPECTED:
        raise RuntimeError('The packaged regression inventory changed; review the required tests before release.')
    if getattr(a, 'quick', False):
        all_tests = quick_inventory(all_tests)
    if a.recheck_ids:
        # 6.6.5 Windows build 2: the quieter second run of exactly the tests that failed
        # under the parallel load; every requested id must be a current inventory method.
        wanted = json.loads(Path(a.recheck_ids).read_text(encoding='utf-8'))
        selected = [test for test in all_tests if test.id() in set(wanted)]
        if sorted(test.id() for test in selected) != sorted(set(wanted)) or len(wanted) != len(set(wanted)):
            raise RuntimeError('A re-check may only name current inventory methods, each once.')
    else:
        selected = [test for i, test in enumerate(all_tests) if i % a.shards == a.shard]
    ids = [test.id() for test in selected]
    timed_out = set()
    class Progress(unittest.TextTestResult):
        # 7.8.0: which failing tests ran out of time (the failure a slow or busy computer explains), by the kind of
        # error, never by words in the test's own code.
        def _note(self, test, err):
            if err is not None and (issubclass(err[0], (TimeoutError, subprocess.TimeoutExpired))
                                    or 'timed out' in str(err[1]).lower()):
                timed_out.add(getattr(test, 'test_case', test).id())
        def addError(self, test, err):
            self._note(test, err); super().addError(test, err)
        def addFailure(self, test, err):
            self._note(test, err); super().addFailure(test, err)
        def addSubTest(self, test, subtest, err):
            self._note(test, err); super().addSubTest(test, subtest, err)
        def stopTest(self, test):
            super().stopTest(test)
            save(evidence/'progress.json', {'completed':self.testsRun, 'total':len(selected), 'current':test.id()})
            if a.cancel_file and Path(a.cancel_file).exists():
                self.stop()
    started = time.monotonic()
    with (evidence/'tests.log').open('w', encoding='utf-8') as log:
        result = unittest.TextTestRunner(stream=log, verbosity=2, resultclass=Progress).run(unittest.TestSuite(selected))
    report = {'methods':result.testsRun, 'failure_reports':len(result.failures), 'error_reports':len(result.errors),
              'skipped':len(result.skipped), 'successful':result.wasSuccessful() and result.testsRun==len(selected) and not result.skipped,
              'expected_methods':len(selected), 'selected_test_ids':ids, 'elapsed_seconds':round(time.monotonic()-started,2),
              'failed_test_ids':sorted({getattr(test, 'test_case', test).id() for test, _ in result.failures + result.errors}),
              'timed_out_test_ids':sorted(timed_out),
              'test_directory_name':Path(tempfile.gettempdir()).name if sys.platform=='win32' else None}
    if test_root is not None:
        try:
            report['test_directory_removed'] = remove_test_root(test_root)
        except OSError:
            report['test_directory_removed'] = False
    save(evidence/'RESULT.json', report)
    return 0 if report['successful'] else 1


def main():
    p=argparse.ArgumentParser();p.add_argument('--candidate',required=True);p.add_argument('--evidence',required=True)
    p.add_argument('--shard',type=int);p.add_argument('--shards',type=int,default=1);p.add_argument('--cancel-file')
    p.add_argument('--recheck-ids')
    # 7.8.0: Setup's install check runs the quick list; without --quick the full check runs exactly as before
    p.add_argument('--quick',action='store_true')
    a=p.parse_args();root=Path(a.candidate).resolve();evidence=Path(a.evidence).resolve();evidence.mkdir(parents=True,exist_ok=True)
    # 6.6.0: the retained classes assert that follow-up jobs stay queued after a save
    # (written before automatic housekeeping). Run them with housekeeping off, like
    # the engine's own runners; the 6.6.0 tests cover housekeeping explicitly.
    os.environ.update(MEMORY_DIRECT_IO='1',PYTHONDONTWRITEBYTECODE='1',PROJECT_MEMORY_HOUSEKEEPING='0');sys.dont_write_bytecode=True
    if a.shard is not None:
        return child(a,root,evidence)
    expected=QUICK_EXPECTED if a.quick else EXPECTED
    mode=['--quick'] if a.quick else []
    workers=min(4,max(1,os.cpu_count() or 1))
    started=time.monotonic();children=[];reports=[]
    try:
        for i in range(workers):
            out=evidence/f'group-{i}';out.mkdir()
            stream=(out/'runner.log').open('w',encoding='utf-8')
            args=[sys.executable,'-B',str(Path(__file__).resolve()),'--candidate',str(root),'--evidence',str(out),
                  '--shard',str(i),'--shards',str(workers)]+mode
            if a.cancel_file:args+=['--cancel-file',a.cancel_file]
            proc=subprocess.Popen(args,stdout=stream,stderr=subprocess.STDOUT)
            children.append((proc,stream,out))
        while any(proc.poll() is None for proc,_,_ in children):
            completed=0
            for _,_,out in children:
                try:completed+=json.loads((out/'progress.json').read_text())['completed']
                except (OSError,ValueError,KeyError):pass
            save(evidence/'progress.json',{'completed':completed,'total':expected,'groups':workers})
            if time.monotonic()-started>1800:
                raise TimeoutError('The complete acceptance suite exceeded thirty minutes.')
            time.sleep(.4)
        for proc,stream,out in children:
            stream.close()
            try:report=json.loads((out/'RESULT.json').read_text())
            except (OSError,ValueError):report={'methods':0,'failure_reports':0,'error_reports':1,'skipped':0,'successful':False,'selected_test_ids':[]}
            report['process_exit']=proc.returncode;reports.append(report)
    finally:
        for proc,stream,_ in children:
            if proc.poll() is None:
                proc.terminate();proc.wait(timeout=30)
            stream.close()
    ids=[test for report in reports for test in report['selected_test_ids']]
    report={'engine_version':candidate_version(root),'expected_methods':expected,'methods':sum(r['methods'] for r in reports),
            'failure_reports':sum(r['failure_reports'] for r in reports),'error_reports':sum(r['error_reports'] for r in reports),
            'skipped':sum(r['skipped'] for r in reports),'successful':all(r['successful'] and r['process_exit']==0 for r in reports)
                and len(ids)==len(set(ids))==expected and sum(r['methods'] for r in reports)==expected,
            'platform':platform.platform(),'groups':workers,'elapsed_seconds':round(time.monotonic()-started,2),
            'scope':QUICK_SCOPE if a.quick else SCOPE}
    if a.quick:
        report['mode']='quick'
    # 7.8.0: the report names the tests that did not pass, with the quick check's plain words for each
    first_failed=sorted({test for r in reports for test in r.get('failed_test_ids',[])})
    report['failed_test_ids']=first_failed
    report['failed_checks']=describe_failed(first_failed,{test for r in reports for test in r.get('timed_out_test_ids',[])})
    failed=recheck_plan(reports,time.monotonic()-started)
    if failed:
        out=evidence/'recheck';out.mkdir()
        (out/'ids.json').write_text(json.dumps(failed),encoding='utf-8')
        save(evidence/'progress.json',{'completed':expected-len(failed),'total':expected,'groups':workers,'recheck':len(failed)})
        args=[sys.executable,'-B',str(Path(__file__).resolve()),'--candidate',str(root),'--evidence',str(out),
              '--shard','0','--shards','1','--recheck-ids',str(out/'ids.json')]+mode
        if a.cancel_file:args+=['--cancel-file',a.cancel_file]
        with (out/'runner.log').open('w',encoding='utf-8') as stream:
            proc=subprocess.Popen(args,stdout=stream,stderr=subprocess.STDOUT)
            try:code=proc.wait(timeout=RECHECK_SECONDS)
            except subprocess.TimeoutExpired:
                proc.terminate();proc.wait(timeout=30);code=None
        try:again=json.loads((out/'RESULT.json').read_text())
        except (OSError,ValueError):again={}
        report=merge_recheck(report,reports,failed,again,code)
        report['elapsed_seconds']=round(time.monotonic()-started,2)
    save(evidence/'RESULT.json',report);print(json.dumps(report))
    return 0 if report['successful'] else 1


SCOPE=('Retained regression suite plus 6.4.2 read-only search and human-wait tests in disposable projects; no methods '
       'skipped; automatic housekeeping off for these retained methods; a test that fails under the parallel load is '
       're-run once on its own and both results are recorded; native host lifecycle unqualified.')
QUICK_SCOPE=('Quick check of what can differ from one computer to another ('+', '.join(QUICK_AREAS)+'): '
             f'{QUICK_EXPECTED} of the {EXPECTED} retained tests, in disposable projects; no methods '
             'skipped; automatic housekeeping off; a test that fails under the parallel load is re-run once on its own '
             'and both results are recorded; the full 166 run on the test machines for every release; native host '
             'lifecycle unqualified.')
RECHECK_LIMIT=8
RECHECK_BEFORE_SECONDS=1500
RECHECK_SECONDS=240


def recheck_plan(reports, elapsed):
    """6.6.5 Windows build 2: the tests worth one quieter re-run, or [].

    A slow computer (for example x64 emulation on Windows on ARM) running four groups at
    once can push a test past its own short time budget. Only when every group finished
    its complete selection with no skips, at most RECHECK_LIMIT distinct known methods
    failed, and there is time left before Setup's own limit, are those methods re-run
    once, alone. A real fault fails again; nothing is skipped or hidden.
    """
    if elapsed > RECHECK_BEFORE_SECONDS:
        return []
    known = {test for r in reports for test in r.get('selected_test_ids', [])}
    failed = sorted({test for r in reports for test in r.get('failed_test_ids', [])})
    complete = all(r.get('methods') == r.get('expected_methods') and not r.get('skipped')
                   and r.get('process_exit') in (0, 1) for r in reports)
    if not failed or not complete or len(failed) > RECHECK_LIMIT or not set(failed) <= known:
        return []
    return failed


def merge_recheck(report, reports, failed, again, code):
    """Record both runs; the check passes only when every re-run method passed."""
    passed = (code == 0 and again.get('successful') is True and again.get('skipped') == 0
              and sorted(again.get('selected_test_ids') or []) == sorted(failed) and again.get('methods') == len(failed))
    ids = [test for r in reports for test in r['selected_test_ids']]
    merged = {**report,
              'first_pass': {'failure_reports': report['failure_reports'], 'error_reports': report['error_reports'],
                             'failed_test_ids': failed},
              'recheck': {'test_ids': failed, 'methods': again.get('methods', 0),
                          'failure_reports': again.get('failure_reports'), 'error_reports': again.get('error_reports'),
                          'skipped': again.get('skipped'), 'elapsed_seconds': again.get('elapsed_seconds'),
                          'process_exit': code, 'successful': passed}}
    if passed:
        expected = report.get('expected_methods', EXPECTED)      # 7.8.0: the quick check's count in quick mode
        merged.update(failure_reports=0, error_reports=0, failed_test_ids=[], failed_checks=[],
                      successful=(report['skipped'] == 0 and len(ids) == len(set(ids)) == expected
                                  and report['methods'] == expected))
    else:
        # 7.8.0: the tests that failed again on their own (all of them when the re-run gave no result: it ran out of
        # time or stopped, `code` None or its report missing)
        again_failed = again.get('failed_test_ids')
        still = sorted(again_failed) if isinstance(again_failed, list) and again.get('methods') == len(failed) else list(failed)
        slow = set(again.get('timed_out_test_ids') or []) | (set(still) if code is None else set())
        merged.update(failed_test_ids=still, failed_checks=describe_failed(still, slow))
    return merged


if __name__=='__main__':raise SystemExit(main())
