# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.6 fixes in the shared engine (both the Mac and the Windows package). Disposable stores only.

Live tests on the slowest supported PC (Windows 11 on ARM):
- W14: an embedding job run inside a short call (1 s of housekeeping, a 5 s save) lost every
  cold model load (4.6-5.2 s there), and Ollama aborts a load when its caller gives up, so these
  attempts could never warm the model. request_complete refused with
  COMPLETION_EVIDENCE_INCOMPLETE until someone called jobs_run with 30 s.
- W17: such an attempt could not release its claim in the time left, and an embedding claim held
  the single embedding slot for 120 s whatever the budget; every other embedding was skipped and
  jobs_run reported no_due_job (Codex pin job: queued, 0 attempts, 11.5 minutes).
- F26/F18: closing a request took many calls: a refused completion, a jobs_run, a second
  completion, and an action hash that agents without Python on the PATH could not compute.
- F19, F20, F29, F30: notes matched by exact words only; "unverified" health wording read as
  "broken"; embedding requests named no context size (Ollama sized it from the computer's
  memory) and no keep-alive (the model unloaded after 5 minutes).
"""
import contextlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import sys
import threading
import time
import unittest
from unittest import mock
import uuid

PACKAGE = Path(__file__).resolve().parents[1]
SCRIPTS = PACKAGE / 'codex-skills-folder/project-memory/scripts'
sys.path.insert(0, str(SCRIPTS))
os.environ.setdefault('MEMORY_DIRECT_IO', '1')

import memory_db  # noqa: E402
import memory_v62_search as search_module  # noqa: E402
import memory_v65_config as config_module  # noqa: E402
import memory_v65_mcp_health as mcp_health  # noqa: E402

import test_v620_m2_completion as completion_cases  # noqa: E402
import test_v660_phase3 as phase3  # noqa: E402

HOUSEKEEPING_ON = {'PROJECT_MEMORY_HOUSEKEEPING': '1', 'PROJECT_MEMORY_HOOK_PROCESS': ''}


def borrow(source):
    """Copy a fixture class's helpers without inheriting its tests."""
    return {name: fn for name, fn in vars(source).items() if callable(fn) and not name.startswith('test_')}


@contextlib.contextmanager
def fake_ollama(models=None, status=200):
    """A local /api/ps endpoint (no model is ever run)."""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != '/api/ps' or status != 200:
                self.send_response(404); self.end_headers(); return
            body = json.dumps({'models': models or []}).encode()
            self.send_response(200); self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)

        def log_message(self, *args):
            pass
    server = HTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    try:
        yield 'http://127.0.0.1:%d' % server.server_address[1]
    finally:
        server.shutdown(); server.server_close()


class EmbeddingRequestTests(unittest.TestCase):
    """F29, F30: one set of runner options and a 30-minute keep-alive on every request."""

    def setUp(self):
        memory_db._EMBED_SEEN.clear(); memory_db._EMBED_WARMING.clear()

    def test_every_embedding_request_names_the_same_options(self):
        sent = []

        def answer(url, payload, timeout):
            sent.append((url, payload))
            return {'embeddings': [[0.5, 0.5]] * len(payload['input'])}
        with mock.patch.object(memory_db, '_http_json', side_effect=answer):
            self.assertEqual(memory_db.embed_texts(['a', 'b'], 'http://localhost:11434/', 'qwen3-embedding:0.6b'),
                             [[0.5, 0.5], [0.5, 0.5]])
        url, payload = sent[0]
        self.assertEqual(url, 'http://localhost:11434/api/embed')
        # 6.6.7 (F34): how long the model stays loaded follows its share of this computer's memory.
        self.assertEqual(payload, {'model': 'qwen3-embedding:0.6b', 'input': ['a', 'b'],
                                   'options': {'num_ctx': 2048},
                                   'keep_alive': memory_db.keep_alive_for('qwen3-embedding:0.6b')})
        self.assertEqual(memory_db.embed_request('m', []),
                         {'model': 'm', 'input': [], 'options': {'num_ctx': 2048}, 'keep_alive': '30m'})

    def test_the_legacy_endpoint_gets_the_same_options(self):
        import urllib.error
        sent = []

        def answer(url, payload, timeout):
            sent.append((url, payload))
            if url.endswith('/api/embed'):
                raise urllib.error.HTTPError(url, 404, 'not found', {}, None)
            return {'embedding': [1.0, 0.0]}
        with mock.patch.object(memory_db, '_http_json', side_effect=answer):
            self.assertEqual(memory_db.embed_texts(['x'], 'http://h:1', 'm', quiet=True), [[1.0, 0.0]])
        self.assertEqual(sent[1][1], {'model': 'm', 'prompt': 'x', 'options': {'num_ctx': 2048}, 'keep_alive': '30m'})

    def test_a_cold_load_and_a_warm_call_are_both_observed(self):
        replies = [{'embeddings': [[1.0]], 'load_duration': 4_800_000_000}, {'embeddings': [[1.0]], 'load_duration': 1_000_000}]
        with mock.patch.object(memory_db, '_http_json', side_effect=lambda *a: replies.pop(0)):
            memory_db.embed_texts(['x'], 'http://h:1', 'm'); memory_db.embed_texts(['y'], 'http://h:1', 'm')
        seen = memory_db._EMBED_SEEN[('http://h:1', 'm')]
        self.assertEqual(seen['load_seconds'], 4.8); self.assertIn('call_seconds', seen); self.assertEqual(seen['state'], 'warm')
        self.assertEqual(memory_db.embedding_model_state('http://h:1', 'm')[0], 'warm')

    def test_model_state_comes_from_ollamas_loaded_model_list(self):
        with fake_ollama([{'name': 'qwen3-embedding:0.6b', 'model': 'qwen3-embedding:0.6b'}]) as url:
            self.assertEqual(memory_db.embedding_model_state(url, 'qwen3-embedding:0.6b')[0], 'warm')
        memory_db._EMBED_SEEN.clear()
        with fake_ollama([{'name': 'nomic-embed-text:latest'}]) as url:
            self.assertEqual(memory_db.embedding_model_state(url, 'nomic-embed-text')[0], 'warm', ':latest is the bare name')
            self.assertEqual(memory_db.embedding_model_state(url, 'qwen3-embedding:0.6b')[0], 'cold')
        memory_db._EMBED_SEEN.clear()
        with fake_ollama(status=404) as url:
            self.assertEqual(memory_db.embedding_model_state(url, 'm')[0], 'unknown', 'another kind of server')
        memory_db._EMBED_SEEN.clear()
        self.assertEqual(memory_db.embedding_model_state('http://127.0.0.1:9', 'm', timeout=0.2)[0], 'unknown', 'nothing listening')

    def test_a_warm_up_sends_no_text_and_is_not_repeated_at_once(self):
        sent = []
        done = threading.Event()

        def answer(url, payload, timeout):
            sent.append(payload); done.set()
            return {'model': payload['model'], 'embeddings': [], 'load_duration': 3_000_000_000}
        with mock.patch.object(memory_db, '_http_json', side_effect=answer):
            self.assertTrue(memory_db.embed_warm_up('http://h:1', 'm'))
            self.assertFalse(memory_db.embed_warm_up('http://h:1', 'm'), 'at most one start every two minutes')
            self.assertTrue(done.wait(5))
            for _ in range(50):
                if ('http://h:1', 'm') in memory_db._EMBED_SEEN:
                    break
                time.sleep(0.05)
        self.assertEqual(sent, [{'model': 'm', 'input': [], 'options': {'num_ctx': 2048}, 'keep_alive': '30m'}])
        self.assertEqual(memory_db._EMBED_SEEN[('http://h:1', 'm')]['load_seconds'], 3.0)


class ConfigurationTests(unittest.TestCase):
    def test_completion_follow_up_budget_is_a_bounded_continuity_control(self):
        self.assertEqual(config_module.DEFAULTS['completion_follow_up_seconds'], 20)
        values, invalid = config_module.parse({'completion_follow_up_seconds': 0}, keys=('completion_follow_up_seconds',))
        self.assertEqual((values, invalid), ({'completion_follow_up_seconds': 0}, []))
        values, invalid = config_module.parse({'completion_follow_up_seconds': 26}, keys=('completion_follow_up_seconds',))
        self.assertEqual(values['completion_follow_up_seconds'], 20); self.assertEqual(invalid, ['completion_follow_up_seconds'])


class ColdModelTests(completion_cases.CompletionTests):
    """W14, W17 and F26 on disposable stores, with the provider path of a real Ollama."""
    for _name in [n for n in vars(completion_cases.CompletionTests) if n.startswith('test')]:
        locals()[_name] = None
    del _name

    def cold(self, profile='local-direct'):
        """A request whose completion needs its embeddings, with a cold local model.

        The fake provider behaves like Ollama with a model that takes longer to load than a
        5 s call has: a call with less time gives up (and the load is aborted), a call with
        time loads it. Nothing else is faked; storage, jobs and completion are the real ones.
        """
        f = self.ready(profile, provider=True)
        f.core.provider = None
        f.model = {'loaded': False, 'calls': [], 'warm_ups': 0}

        def embed(texts, endpoint, model, timeout=30, quiet=False):
            f.model['calls'].append(round(timeout, 2))
            if not f.model['loaded']:
                if timeout < 5:
                    return None
                f.model['loaded'] = True
            return [[1.0, 0.0, 0.5] for _ in texts]

        def state(endpoint, model, **kw):
            return ('warm' if f.model['loaded'] else 'cold'), {}

        def warm_up(endpoint, model, **kw):
            f.model['warm_ups'] += 1
            return True
        for name, value in (('embed_texts', embed), ('embedding_model_state', state), ('embed_warm_up', warm_up)):
            patcher = mock.patch.object(f.core.L, name, value); patcher.start(); self.addCleanup(patcher.stop)
        return f

    def jobs(self, f, receipt=None, kind=None):
        sql = 'SELECT * FROM pm_jobs WHERE 1=1'; args = []
        if receipt:
            sql += ' AND receipt_id=?'; args.append(receipt)
        if kind:
            sql += ' AND kind=?'; args.append(kind)
        return self.query(f, sql, tuple(args))

    def test_a_short_save_leaves_a_cold_embedding_queued_unclaimed_and_untried(self):
        for profile in ('local-direct', 'offline-copy'):
            with self.subTest(profile=profile):
                f = self.cold(profile)
                # 6.6.7 (F45): 7.8 s, still short of the 8 s cold load, leaves a busy 2-vCPU Windows
                # runner time for the INDEX and continuity jobs (5 s did not, a hosted test run).
                _, out = self.saved(f, self.source_request(f, wait_for='follow_up', deadline_ms=7800))
                embedding = self.jobs(f, out['receipt_id'], 'embedding')[0]
                self.assertEqual((embedding['state'], embedding['attempts'], embedding['claim_owner']), ('queued', 0, None))
                for row in self.jobs(f, out['receipt_id']):
                    if row['kind'] != 'embedding':
                        self.assertEqual(row['state'], 'succeeded', 'other kinds go on: ' + row['kind'])
                worker = out['follow_up']['worker_result']['data']
                self.assertEqual(worker['stop_reason'], 'embedding_model_loading', worker)
                wait = worker['embedding_wait']
                self.assertEqual((wait['reason'], wait['model_state'], wait['required_ms']), ('embedding_model_loading', 'cold', 8000))
                self.assertLess(wait['remaining_ms'], 8000); self.assertTrue(wait['warm_up_started'])
                self.assertEqual(f.model['calls'], [], 'no doomed provider call')
                self.assertEqual(out['follow_up']['state'], 'pending')
                run = f.core.execute('jobs_run', self.request(f, receipt_id=out['receipt_id'], max_jobs=20, deadline_ms=30000))
                self.assertTrue(run['ok'], run)
                self.assertEqual(self.jobs(f, out['receipt_id'], 'embedding')[0]['state'], 'succeeded')
                self.assertGreaterEqual(min(f.model['calls']), 5)

    def test_completion_finishes_the_waiting_follow_up_itself(self):
        """The golden path of the Codex pin job and the Claude Code close-out: save, complete,
        verified, with no refusal and no jobs_run in between."""
        for profile in ('local-direct', 'offline-copy'):
            with self.subTest(profile=profile):
                f = self.cold(profile)
                with mock.patch.dict(os.environ, HOUSEKEEPING_ON):
                    _, saved = self.saved(f, self.source_request(f, wait_for='follow_up', deadline_ms=5000))
                    self.assertEqual(self.jobs(f, saved['receipt_id'], 'embedding')[0]['attempts'], 0)
                    out = f.core.execute('request_complete', self.complete_request(f))
                self.assertTrue(out['ok'], out.get('error'))
                self.assertEqual(out['data']['completion_state'], 'completion_pending')
                self.assertEqual(self.jobs(f, saved['receipt_id'], 'embedding')[0]['state'], 'succeeded')
                self.assertEqual({row['state'] for row in self.jobs(f, out['receipt_id'])}, {'succeeded'},
                                 'the completion\'s own INDEX and continuity jobs ran after it')
                read = f.core.execute('resume_task', self.resume_request(f))
                self.assertTrue(read['ok'], read.get('error'))
                self.assertEqual(read['data']['completion_state'], 'completed', read)
                self.assertTrue(read['data']['completion_verified'])
                self.assertGreaterEqual(min(f.model['calls']), 5, 'every provider call had time for the load')

    def test_switched_off_the_completion_refuses_as_before(self):
        f = self.cold()
        with (f.memory / 'config.yaml').open('a') as stream:
            stream.write('continuity:\n  completion_follow_up_seconds: 0\n')
        with mock.patch.dict(os.environ, HOUSEKEEPING_ON):
            self.saved(f, self.source_request(f, wait_for='follow_up', deadline_ms=5000))
            out = f.core.execute('request_complete', self.complete_request(f))
        self.assertFalse(out['ok'], out); self.assertEqual(out['error']['code'], 'COMPLETION_EVIDENCE_INCOMPLETE')

    def test_a_warm_model_needs_its_own_observed_call_time(self):
        f = self.cold()
        f.core.L.embedding_model_state = lambda endpoint, model, **kw: ('warm', {'call_seconds': 0.6})
        f.core.embedding_config = f.core.L.embed_config(str(f.memory))
        f.core.worker_storage_cost = 0.0
        seconds, state = f.core._embedding_admission()
        self.assertEqual(state, 'warm'); self.assertAlmostEqual(seconds, 1.8)
        f.core.L.embedding_model_state = lambda endpoint, model, **kw: ('cold', {'load_seconds': 1.0})
        self.assertEqual(f.core._embedding_admission(), (2.5, 'cold'), 'a measured fast cold load')
        f.core.L.embedding_model_state = lambda endpoint, model, **kw: ('unknown', {})
        self.assertEqual(f.core._embedding_admission()[1], 'unknown')
        self.assertLess(f.core._embedding_admission()[0], 2, 'an unknown provider keeps the earlier floor')


class RequestSummaryHousekeepingTests(phase3.PastRequestsTier):
    """W17's trigger: after every save, housekeeping (1 s) tried the request-summary embedding."""
    for _name in [n for n in vars(phase3.PastRequestsTier) if n.startswith('test')]:
        locals()[_name] = None
    del _name

    def summary_fixture(self, state):
        f = self.provider_fixture(); f.core.provider = None; f.calls = []

        def embed(texts, endpoint, model, timeout=30, quiet=False):
            f.calls.append(timeout)
            return [[1.0, 0.0, 0.5] for _ in texts]
        for name, value in (('embed_texts', embed), ('embedding_model_state', lambda endpoint, model, **kw: state),
                            ('embed_warm_up', lambda *a, **k: True)):
            patcher = mock.patch.object(f.core.L, name, value); patcher.start(); self.addCleanup(patcher.stop)
        return f

    def summary_job(self, f, out):
        return self.query(f, "SELECT * FROM pm_jobs WHERE receipt_id=? AND kind='embedding'", (out['receipt_id'],))[0]

    def test_housekeeping_never_tries_a_cold_request_summary_embedding(self):
        f = self.summary_fixture(('cold', {}))
        with mock.patch.dict(os.environ, HOUSEKEEPING_ON):
            _, out = self.capture(f)
        job = self.summary_job(f, out)
        self.assertEqual((job['state'], job['attempts'], job['claim_owner']), ('queued', 0, None), job)
        self.assertEqual(f.calls, [])

    def test_a_loaded_fast_model_still_embeds_the_summary_during_housekeeping(self):
        f = self.summary_fixture(('warm', {'call_seconds': 0.02}))
        with mock.patch.dict(os.environ, HOUSEKEEPING_ON):
            req, out = self.capture(f)
        self.assertEqual(self.summary_job(f, out)['state'], 'succeeded')
        rid = req['structured_request']['active_request_id']
        self.assertEqual(len(self.query(f, "SELECT * FROM pm_vectors WHERE kind='task' AND record_id=?", (rid,))), 1)

    def test_a_loaded_slow_model_is_left_for_a_longer_call(self):
        f = self.summary_fixture(('warm', {'call_seconds': 0.6}))      # the VM: 0.3-0.6 s per warm call
        with mock.patch.dict(os.environ, HOUSEKEEPING_ON):
            _, out = self.capture(f)
        job = self.summary_job(f, out)
        self.assertEqual((job['state'], job['attempts']), ('queued', 0), job)


class EmbeddingSlotTests(phase3.PastRequestsTier):
    """W17: a claim left by a short worker no longer holds the embedding slot for 120 s."""
    for _name in [n for n in vars(phase3.PastRequestsTier) if n.startswith('test')]:
        locals()[_name] = None
    del _name

    def jobs_request(self, f, **kw):
        return self.req(f, operation_id=str(uuid.uuid4()), context_generation=f.identity['context_generation'], **kw)

    def two_waiting_embeddings(self):
        f = self.provider_fixture()
        self.capture(f)
        other = self.body(f, workflow='lighthouse-cards'); other['objective'] = 'List the lighthouse library cards; do not publish.'
        self.capture(f, mode='additional', body=other)   # two request summaries wait for their vectors
        ids = [row['job_id'] for row in self.query(
            f, "SELECT job_id FROM pm_jobs WHERE kind='embedding' AND state='queued' ORDER BY created_at_ms,job_id")]
        self.assertEqual(len(ids), 2)
        return f, ids

    def dead_short_worker(self, f, job_id, deadline_ms=1000):
        """A worker claims one embedding, runs out of time and cannot release its claim
        (the W17 state, as in test_v610_r3's exhausted-cleanup case)."""
        hit = []

        def fault(name, core, details):
            if name == 'job_claimed' and details['job']['job_id'] == job_id and not hit:
                hit.append(details['job']); core.deadline = core.worker_cleanup_deadline = time.monotonic() - 1
        f.core.fault_hook = fault
        try:
            out = f.core.execute('jobs_run', self.jobs_request(f, job_ids=[job_id], max_jobs=1, deadline_ms=deadline_ms))
        finally:
            f.core.fault_hook = None
        self.assertTrue(hit); self.assertFalse(out['ok'], out)
        self.assertEqual(out['data']['unresolved_claim']['job_id'], job_id)
        row = self.query(f, 'SELECT * FROM pm_jobs WHERE job_id=?', (job_id,))[0]
        self.assertEqual(row['state'], 'running')
        return row

    def test_a_dead_short_worker_blocks_embeddings_for_at_most_its_budget_plus_30_s(self):
        f, (first, second) = self.two_waiting_embeddings()
        row = self.dead_short_worker(f, first)
        lifetime = row['claim_expires_at_ms'] - row['updated_at_ms']
        self.assertGreaterEqual(lifetime, 29000); self.assertLessEqual(lifetime, 31500)
        busy = f.core.execute('jobs_run', self.jobs_request(f, job_ids=[first, second], max_jobs=20, deadline_ms=30000))
        self.assertTrue(busy['ok'], busy)
        self.assertEqual(busy['data']['stop_reason'], 'embedding_slot_busy', busy['data'])
        wait = busy['data']['embedding_wait']
        self.assertEqual((wait['job_id'], wait['slot_job_id'], wait['slot_claim_expires_at_ms']),
                         (second, first, row['claim_expires_at_ms']))
        now = f.core.now(); f.core.clock = lambda: now + 32000
        done = f.core.execute('jobs_run', self.jobs_request(f, job_ids=[first, second], max_jobs=20, deadline_ms=30000))
        self.assertTrue(done['ok'], done)
        states = [r['state'] for r in self.query(f, "SELECT state FROM pm_jobs WHERE kind='embedding'")]
        self.assertEqual(states, ['succeeded', 'succeeded'])

    def test_a_long_worker_keeps_a_long_claim(self):
        f, (first, _) = self.two_waiting_embeddings()
        row = self.dead_short_worker(f, first, deadline_ms=30000)
        self.assertGreaterEqual(row['claim_expires_at_ms'] - row['updated_at_ms'], 58000)
        self.assertLessEqual(row['claim_expires_at_ms'] - row['updated_at_ms'], 60500)


class ActionDigestTests(completion_cases.CompletionTests):
    """F18: request_plan_action computes action_sha256 when it is left out."""
    for _name in [n for n in vars(completion_cases.CompletionTests) if n.startswith('test')]:
        locals()[_name] = None
    del _name

    def test_the_engine_computes_a_missing_action_digest_and_replays_it(self):
        for profile in ('local-direct', 'offline-copy'):
            with self.subTest(profile=profile):
                f = self.fresh_captured(profile)
                req = self.plan_req(f, typ='source_operation'); digest = req.pop('action_sha256')
                out = f.core.execute('request_plan_action', req)
                self.assertTrue(out['ok'], out.get('error'))
                again = f.core.execute('request_plan_action', dict(req))
                self.assertTrue(again['ok'], again); self.assertTrue(again['replayed']); self.assertEqual(again['receipt_id'], out['receipt_id'])
                named = f.core.execute('request_plan_action', dict(req, action_sha256=digest))
                self.assertTrue(named['ok'], named); self.assertEqual(named['receipt_id'], out['receipt_id'])
                wrong = f.core.execute('request_plan_action', dict(req, action_sha256='0' * 64))
                self.assertFalse(wrong['ok']); self.assertEqual(wrong['error']['code'], 'IDEMPOTENCY_KEY_REUSE')

    def test_a_supplied_wrong_digest_is_still_refused_on_a_fresh_plan(self):
        f = self.fresh_captured('local-direct')
        req = self.plan_req(f, typ='source_operation'); req['action_sha256'] = '0' * 64
        out = f.core.execute('request_plan_action', req)
        self.assertFalse(out['ok']); self.assertEqual(out['error']['code'], 'IDEMPOTENCY_KEY_REUSE')


class NotesMatchingTests(phase3.NotesTier):
    """F19: word endings are ignored; with no match the newest notes come back, labelled."""
    for _name in [n for n in vars(phase3.NotesTier) if n.startswith('test')]:
        locals()[_name] = None
    del _name

    def test_word_endings_no_longer_hide_a_note(self):
        self.assertEqual(search_module._stem('filtering'), 'filter'); self.assertEqual(search_module._stem('libraries'), 'library')
        self.assertEqual(search_module._score(['filtering'], 'Filters notes by title'), 1)
        f = self.notes_fixture()
        tier = self.notes(self.search(f, query='violets checking', intent='auto'))
        self.assertEqual(tier['matching'], 'keywords')
        texts = {item['note'] for item in tier['items']}
        self.assertIn('Checked the violet lending card fixture', texts)
        self.assertIn('Keep the violet lending card wording exactly as the person wrote it', texts)

    def test_a_broad_question_gets_the_newest_notes_labelled_unmatched(self):
        f = self.notes_fixture()
        tier = self.notes(self.search(f, query='what happened in the project yesterday', intent='auto'))
        self.assertEqual((tier['matching'], tier['matched']), ('recent_unmatched', 0))
        self.assertTrue(1 <= len(tier['items']) <= 3); self.assertIn('may be unrelated', tier['note'])
        self.assertEqual(tier['authority'], 'provisional')


class HealthWordingTests(unittest.TestCase):
    """F20 and F24: plain sentences beside the states; nothing about the states changes."""

    def test_every_state_has_a_plain_sentence(self):
        working = mcp_health.automatic_checkpointing_note(
            {'automatic_checkpointing': 'unverified', 'reason': 'observed_activity_not_full_delivery_qualification'})
        self.assertIn('seen working', working); self.assertIn('not a failure', working)
        for state in ('verified_in_use', 'degraded', 'unavailable', 'unknown', 'unverified', None):
            note = mcp_health.automatic_checkpointing_note({'automatic_checkpointing': state})
            self.assertTrue(isinstance(note, str) and 20 < len(note) < 200, (state, note))

    def test_discover_and_health_status_carry_the_sentence(self):
        report = {'state': 'unverified', 'reason': 'observed_activity_not_full_delivery_qualification',
                  'automatic_checkpointing': 'unverified', 'identity_exact': False, 'continuous_monitoring': False}
        found = mcp_health.attach_report({'ok': True, 'data': {}}, report, 'discover', {})
        self.assertIn('seen working', found['data']['memory_health']['automatic_checkpointing_note'])
        self.assertEqual(found['data']['memory_health']['automatic_checkpointing'], 'unverified')
        health = mcp_health.attach_report({'ok': True, 'data': {}}, report, 'health_status', {})
        self.assertIn('seen working', health['data']['automatic_checkpointing_note'])

    def test_the_native_identity_diagnostic_says_a_missing_identity_is_expected(self):
        for folder in ('codex-plugin-folder', 'claude-plugin-folder'):
            text = (PACKAGE / folder / 'project-memory/mcp-server/project_memory_server.py').read_text(encoding='utf-8')
            self.assertIn("'note':('This host sent no native chat identity with the call, which is expected for '", text)


class SharedSourceTests(unittest.TestCase):
    """Both packages carry the 6.6.5 Windows build 3 helper-program change (W15)."""

    def test_helper_programs_never_inherit_stdin_in_any_runtime_copy(self):
        for folder in ('codex-skills-folder/project-memory/scripts', 'codex-plugin-folder/project-memory/mcp-server',
                       'claude-plugin-folder/project-memory/mcp-server'):
            text = (PACKAGE / folder / 'memory_db.py').read_text(encoding='utf-8')
            self.assertIn('def run_quiet(argv, *, timeout, cwd=None, env=None):', text)
            self.assertIn("p = run_quiet(['git', '-C', root, *argv], timeout=5)", text)


if __name__ == '__main__':
    unittest.main()
