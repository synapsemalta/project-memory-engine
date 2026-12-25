# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""One fixed U10 correctness matrix; synthetic callbacks, no speed qualification.

Each cell uses one disposable store shared by 1/3/5 distinct API-2 clients and
one recovery reader. Threads have distinct Core instances and use the real OS
storage guard and SQLite. This is portable in-process concurrency evidence,
not process-death coverage, native input capture, p95, or platform certification.
"""
import concurrent.futures
import contextlib
import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import traceback
import uuid

import pytest

from test_v620_m1 import M1Fixture
from test_v620_m2_bootstrap import BootstrapTests
from test_v620_m2_capture import CaptureTests
from test_v620_m2_completion import CompletionTests
from test_v620_m3_handoff import configure


# 7.1: PM_M3_U10_REPORT, else a temporary folder of this run (before, three folders above the engine).
REPORT = Path(os.environ.get('PM_M3_U10_REPORT') or Path(tempfile.gettempdir()) / ('pm-u10-%d' % os.getpid()) / 'u10-draft.json')


class U10Tests(M1Fixture):
    # Reuse only supported-workflow helpers, never inherited test methods.
    for _name, _fn in vars(CompletionTests).items():
        if callable(_fn) and not _name.startswith('test_'):
            locals()[_name] = _fn

    def client(self, base, index, profile):
        t = copy.copy(base)
        t.identity = copy.deepcopy(base.identity)
        t.identity2 = copy.deepcopy(base.identity2)
        t.identity2.update(host_session_key='portable:u10-' + str(index), agent_id='client-' + str(index))
        t.identity.update(t.identity2)
        t.core = base.module.Core(base.legacy, str(base.db), direct_io=profile == 'local-direct')
        task_id = 'TASK-U10-' + str(index)
        q = BootstrapTests().open_request(t)
        q['task_id'] = task_id
        q['scope']['task_id'] = task_id
        opened = t.core.execute('task_open', q)
        self.assertTrue(opened['ok'], opened)
        t.identity.update(task_run_id=opened['data']['task_run_id'], context_generation=opened['data']['context_generation'])
        t.u10_task_id = task_id
        t.u10_index = index
        self.adapter(t)  # Explicit synthetic current-input callback.
        cap = CaptureTests()
        cap.observe(t)
        body = cap.body(t, workflow='u10-client-' + str(index))
        body['scope']['task_id'] = task_id
        body['objective'] = 'Older captured objective for client ' + str(index)
        body['required_outputs'] = ['batch-manifest', 'recovery-note']
        body['completion_conditions'] = [
            {'condition_id': 'source-content', 'validator': 'manifest_fields_equal',
             'output_id': 'batch-manifest', 'expected': {'summary': 'newest-source-' + str(index)}},
            {'condition_id': 'source-jobs', 'validator': 'receipt_complete',
             'output_id': 'batch-manifest', 'expected': {'embeddings': 'required'}},
            {'condition_id': 'recovered-note', 'validator': 'artifact_verified', 'output_id': 'recovery-note'}]
        captured = cap.capture_request(t, body=body)
        out = t.core.execute('request_capture', captured)
        self.assertTrue(out['ok'], out)
        t.active_request_id = body['active_request_id']
        t.u10_body = body
        return t

    def scoped(self, t, operation, **extra):
        q = {'api_version': 2, 'request_id': str(uuid.uuid4()), 'operation_id': str(uuid.uuid4()), **t.identity2,
             'task_run_id': t.identity['task_run_id'], 'context_generation': t.identity['context_generation'],
             'deadline_ms': 30000, **extra}
        return t.core.execute(operation, q)

    def inventory(self, t, receipt):
        out = self.scoped(t, 'jobs_status', receipt_id=receipt, include_completed=True, limit=100)
        self.assertTrue(out['ok'], out)
        self.assertFalse(out['data']['has_more'], out)
        return out['data']['jobs']

    def drain_required(self, t, receipt, observations):
        # A slot-blocked poll may truthfully return no work while another client
        # owns a slot. Reobserve and retry only this existing receipt, bounded.
        deadline = time.monotonic() + 30
        calls = 0
        while calls < 100 and time.monotonic() < deadline:
            calls += 1
            out = self.scoped(t, 'jobs_run', receipt_id=receipt, max_jobs=100)
            self.assertTrue(out['ok'], out)
            observations['handoffs'] += sum(e['event'] == 'embedding_transition_published' and
                e.get('decision') == 'handed_off' for e in t.core.last_worker_trace)
            state = out['data']['completion_claim_handoff']
            self.assertEqual(state['effective'], observations['handoff_requested'], state)
            rows = self.inventory(t, receipt)
            if all(row['state'] in ('succeeded', 'obsolete') for row in rows):
                observations['drain_calls'] += calls
                observations['required_inventories'].append({'receipt_id': receipt,
                    'jobs': [{k: row[k] for k in ('job_id', 'kind', 'state')} for row in rows]})
                return rows
            self.assertFalse(any(row['state'] in ('failed', 'blocked') for row in rows), rows)
            time.sleep(.005)
        self.fail('Receipt drain did not finish within fixed U10 bound: ' + receipt)

    def run_cell(self, profile, clients, parallel, on):
        bootstrap = BootstrapTests()
        base = bootstrap.fresh(profile)
        started = time.monotonic()
        cell = {'profile': profile, 'clients': clients, 'worker_limit': parallel,
                'handoff_requested': on, 'trial': 1, 'status': 'running', 'client_results': [],
                'reader': {'reads': 0, 'successful': 0, 'pending_refusals': 0,
                           'successful_during_provider': 0, 'latency_ms': []},
                'provider_calls': [], 'synthetic_current_input_attestor': True,
                'portable_threads_same_store': True, 'native_capture_claim': False}
        try:
            actors = [self.client(base, index, profile) for index in range(clients)]
            lock = threading.Lock()
            active_providers = [0]
            reader_during_provider = threading.Event()
            stop_reader = threading.Event()
            barrier = threading.Barrier(clients + 1)
            readers = []
            for actor in actors:
                reader = copy.copy(actor)
                reader.identity = actor.identity  # Observe the actual reset generation.
                reader.core = base.module.Core(base.legacy, str(base.db), direct_io=profile == 'local-direct')
                self.adapter(reader)
                readers.append(reader)
            def provider(texts, identity, timeout):
                payload = json.loads(json.loads(texts[0])['content']['next_action'])
                index = payload['u10_client']
                delay = .012 if payload['u10_size'] == 'short' else .035
                begin = time.monotonic()
                with lock:
                    active_providers[0] += 1
                    entry = {'client': index, 'ordinal': payload['u10_ordinal'],
                             'started_ms': (begin - started) * 1000,
                             'active': active_providers[0], 'simulated_delay_ms': delay * 1000}
                    cell['provider_calls'].append(entry)
                try:
                    # Ensure the fixture measures an actual successful recovery
                    # read while a provider is outside database ownership.
                    # 6.6.7 (F45): 3 s was too tight on busy machines (failed on idle 2-core runs too).
                    if not reader_during_provider.wait(min(10, timeout)):
                        raise AssertionError('Recovery reader did not progress during provider work')
                    time.sleep(min(delay, max(0, timeout)))
                    return [[1.0, float(index + 1), float(payload['u10_ordinal'] + 1)] for _ in texts]
                finally:
                    with lock:
                        active_providers[0] -= 1
                        entry['finished_ms'] = (time.monotonic() - started) * 1000
            for actor in actors:
                actor.core.provider = provider

            def reader_loop():
                barrier.wait(timeout=15)
                while not stop_reader.is_set():
                    for actor in readers:
                        begin = time.monotonic()
                        with lock:
                            provider_active = active_providers[0] > 0
                        out = actor.core.execute('resume_task', self.resume_request(actor))
                        elapsed = (time.monotonic() - begin) * 1000
                        with lock:
                            stats = cell['reader']
                            stats['reads'] += 1
                            stats['latency_ms'].append(elapsed)
                            if out['ok']:
                                stats['successful'] += 1
                                selected = out['data']['selected_request']
                                self.assertEqual(selected['ref']['id'], actor.active_request_id)
                                self.assertIn(selected['request']['objective'],
                                    ['Older captured objective for client ' + str(actor.u10_index),
                                     'Newest captured objective for client ' + str(actor.u10_index)])
                                if out['data'].get('completion_state') == 'completed':
                                    self.assertEqual(selected['request']['objective'],
                                        'Newest captured objective for client ' + str(actor.u10_index))
                                    self.assertTrue(out['data'].get('completion_verified'), out)
                                if provider_active:
                                    stats['successful_during_provider'] += 1
                                    reader_during_provider.set()
                            else:
                                code = out['error']['code']
                                stats['pending_refusals'] += code == 'REQUEST_CAPTURE_PENDING'
                                self.assertIn(code, {'REQUEST_CAPTURE_PENDING', 'REQUEST_RECOVERY_INCOMPLETE',
                                    'REBASE_REQUIRED', 'STALE_REQUEST', 'STALE_CONTEXT', 'STORAGE_BUSY',
                                    'COMPLETION_EVIDENCE_INCOMPLETE'}, out)
                                self.assertNotEqual(out['data'].get('completion_state'), 'completed')
                    stop_reader.wait(.005)

            def workflow(t):
                metrics = {'client': t.u10_index, 'handoff_requested': on, 'handoffs': 0,
                           'drain_calls': 0, 'required_inventories': [], 'phase_ms': {}}
                phase = time.monotonic()
                barrier.wait(timeout=15)
                cap = CaptureTests()
                cap.observe(t)
                refused = t.core.execute('resume_task', self.resume_request(t))
                self.assertFalse(refused['ok'], refused)
                self.assertEqual(refused['error']['code'], 'REQUEST_CAPTURE_PENDING', refused)
                self.assertNotEqual(refused['data'].get('completion_state'), 'completed')
                body = copy.deepcopy(t.u10_body)
                body['objective'] = 'Newest captured objective for client ' + str(t.u10_index)
                capture = cap.capture_request(t, mode='revise', rid=t.active_request_id, body=body)
                revised = t.core.execute('request_capture', capture)
                self.assertTrue(revised['ok'], revised)
                current = self.current(t)
                self.assertEqual(current['ref']['intent_revision'], 2)
                metrics['pending_notice_refused'] = True
                metrics['captured_ref'] = current['ref']
                metrics['phase_ms']['capture'] = (time.monotonic() - phase) * 1000
                t.source_plan, _ = self.reserve(t, typ='source_operation')
                prepared = t.core.execute('prepare_context', self.prepare_request(t))
                self.assertTrue(prepared['ok'], prepared)
                t.source_context = prepared['data']['context_id']
                count = 6 if t.u10_index == clients - 1 or t.u10_index % 2 else 2
                size = 'long' if count == 6 else 'short'
                source = self.source_request(t)
                source['mutations'] = [{'action': 'create', 'kind': 'task',
                    'id': 'U10-%d-%d' % (t.u10_index, n), 'expected_version': 0,
                    'content': {'summary': 'newest-source-' + str(t.u10_index),
                                'next_action': json.dumps({'u10_client': t.u10_index, 'u10_ordinal': n, 'u10_size': size})}}
                    for n in range(count)]
                source['output_records'] = {'batch-manifest': [{'kind': 'task', 'id': m['id']} for m in source['mutations']]}
                saved = t.core.execute('commit_memory', source)
                self.assertTrue(saved['ok'], saved)
                metrics['source_receipt'] = saved['receipt_id']
                metrics['embedding_jobs_expected'] = count
                pre_complete = t.core.execute('request_complete', self.complete_request(t))
                self.assertFalse(pre_complete['ok'], pre_complete)
                self.assertNotEqual(pre_complete['data'].get('completion_state'), 'completed')
                plan, _ = self.reserve(t, typ='artifact', output='recovery-note')
                artifact = {'memory_action': self.metadata(t, plan, oid='recovery-note'),
                            'content': {'summary': 'Surviving newest intent for ' + str(t.u10_index)}}
                path = t.core.project_root / ('u10-note-%d.json' % t.u10_index)
                path.write_text(json.dumps(artifact))
                proof = {'type': 'artifact', 'output_id': 'recovery-note', 'path': path.name,
                         'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
                progress = t.core.execute('request_progress', self.observe_req(t, plan['action']['action_id'],
                    state='verified', evidence=[proof], complete=['recovery-note']))
                self.assertTrue(progress['ok'], progress)
                reset = t.core.execute('context_reset', self.reset_request(t))
                self.assertTrue(reset['ok'], reset)
                t.identity['context_generation'] = reset['data']['context_generation']
                recovery_started = time.monotonic()
                recovered = t.core.execute('resume_task', self.resume_request(t))
                self.assertTrue(recovered['ok'], recovered)
                selected = recovered['data']['selected_request']
                self.assertEqual(selected['request']['objective'], body['objective'])
                self.assertEqual(selected['ref']['intent_revision'], 2)
                self.assertEqual(set(selected['request']['progress']['completed_stages']), {'recovery-note'})
                self.assertNotEqual(recovered['data']['completion_state'], 'completed')
                metrics['recovery_ms'] = (time.monotonic() - recovery_started) * 1000
                metrics['recovered_objective'] = selected['request']['objective']
                self.drain_required(t, saved['receipt_id'], metrics)
                self.drain_required(t, progress['receipt_id'], metrics)
                metrics['concurrent_work_ms'] = (time.monotonic() - phase) * 1000
                return metrics

            def finalize(t, metrics):
                # All client work and the reader have joined. Final optimistic
                # confirmation now observes a quiescent fixture; a concurrent
                # refusal was never counted as completion in earlier drafts.
                phase = time.monotonic()
                baseline = t.core.execute('prepare_context', self.prepare_request(t))
                self.assertTrue(baseline['ok'], baseline)
                t.source_context = baseline['data']['context_id']
                completed = t.core.execute('request_complete', self.complete_request(t))
                self.assertTrue(completed['ok'], completed)
                self.assertEqual(completed['data']['completion_state'], 'completion_pending')
                before_final = t.core.execute('resume_task', self.resume_request(t))
                self.assertTrue(before_final['ok'], before_final)
                self.assertNotEqual(before_final['data']['completion_state'], 'completed')
                self.drain_required(t, completed['receipt_id'], metrics)
                final = t.core.execute('resume_task', self.resume_request(t))
                self.assertTrue(final['ok'], final)
                self.assertEqual(final['data']['completion_state'], 'completed', final)
                self.assertTrue(final['data']['completion_verified'], final)
                self.assertEqual(final['data']['selected_request']['request']['objective'],
                                 'Newest captured objective for client ' + str(t.u10_index))
                source_jobs = self.inventory(t, metrics['source_receipt'])
                self.assertEqual(len([j for j in source_jobs if j['kind'] == 'embedding']), metrics['embedding_jobs_expected'])
                self.assertTrue(all(j['state'] == 'succeeded' for j in source_jobs if j['kind'] == 'embedding'))
                metrics['final_verified'] = True
                metrics['quiescent_finalization_ms'] = (time.monotonic() - phase) * 1000

            # The issuer makes a read-only schema-8 observation outside execute;
            # restore the temporary observer declaration immediately afterward.
            with contextlib.ExitStack() as permits:
                for actor in actors:
                    prior = getattr(actor.core, '_supported_durable_schema', None)
                    actor.core._supported_durable_schema = 8
                    actor.core.deadline = float('inf')
                    try:
                        permits.enter_context(configure(actor, on, parallel))
                    finally:
                        if prior is None:
                            actor.core.__dict__.pop('_supported_durable_schema', None)
                        else:
                            actor.core._supported_durable_schema = prior
                with concurrent.futures.ThreadPoolExecutor(max_workers=clients + 1) as pool:
                    reader_future = pool.submit(reader_loop)
                    futures = [pool.submit(workflow, actor) for actor in actors]
                    try:
                        for future in futures:
                            cell['client_results'].append(future.result(timeout=90))
                    finally:
                        stop_reader.set()
                    reader_future.result(timeout=15)
                for actor, metrics in zip(actors, cell['client_results']):
                    finalize(actor, metrics)
            self.assertEqual(len(cell['client_results']), clients)
            self.assertGreater(cell['reader']['successful_during_provider'], 0)
            self.assertEqual(len(cell['provider_calls']), sum(x['embedding_jobs_expected'] for x in cell['client_results']))
            self.assertLessEqual(max(x['active'] for x in cell['provider_calls']), parallel)
            if not on:
                self.assertEqual(sum(x['handoffs'] for x in cell['client_results']), 0)
            cell['status'] = 'passed'
        except Exception as error:
            cell['status'] = 'failed'
            cell['failure'] = {'type': type(error).__name__, 'message': str(error)[:12000],
                               'traceback': traceback.format_exc()[-10000:]}
            raise
        finally:
            cell['elapsed_ms'] = (time.monotonic() - started) * 1000
            self.u10_report['cells'].append(cell)
            self.write_u10_report()
            bootstrap.doCleanups()
        return cell

    def write_u10_report(self):
        REPORT.parent.mkdir(parents=True, exist_ok=True)
        REPORT.write_text(json.dumps(self.u10_report, indent=2))

    # 7.0.2: 24 cells take about 10 minutes alone; the suite's 600-second guard is for hangs, and each client keeps
    # its own 90-second limit. No speed gate (see the report's timing_kind).
    @pytest.mark.timeout(2400)
    def test_concurrent_request_recovery_and_reader_progress_off_on(self):
        if REPORT.exists():
            old = json.loads(REPORT.read_text())
            old_attempt = old.get('attempt', 1)
            archive = REPORT.with_name(REPORT.stem + '-attempt-%02d.json' % old_attempt)
            if not archive.exists():
                archive.write_text(json.dumps(old, indent=2))
        else:
            old_attempt = 0
        self.u10_report = {'method': self._testMethodName, 'attempt': old_attempt + 1,
            'planned_cells': 24, 'repetitions_per_cell': 1, 'qualification': False,
            'timing_kind': 'single-trial diagnostic; no p95 or speed gate',
            'test_source_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'host_callback_coverage': 'synthetic portable_explicit; not native host input evidence', 'cells': []}
        for profile in ('local-direct', 'offline-copy'):
            for clients in (1, 3, 5):
                for parallel in (1, 2):
                    for on in (False, True):
                        with self.subTest(profile=profile, clients=clients, worker_limit=parallel, handoff=on):
                            self.run_cell(profile, clients, parallel, on)
        self.u10_report['passed_cells'] = sum(c['status'] == 'passed' for c in self.u10_report['cells'])
        self.write_u10_report()
        self.assertEqual(self.u10_report['passed_cells'], 24)
