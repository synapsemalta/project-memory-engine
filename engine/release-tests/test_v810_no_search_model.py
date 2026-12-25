# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.1.0: on a computer without the search model a request counts as finished.

Until 8.0.5 a save was kept there and found by its words, but completing its request was refused for ever
(COMPLETION_EVIDENCE_INCOMPLETE): the record's search vector is one of the save's follow-up jobs, and without a model it
is never made. From 8.1.0 the vector is owed: the save counts, the job stays and makes the vector once the model is
there. A model that is only slow or loading is still waited for, and so is a project that says "required".
Disposable stores and synthetic host contexts only; not desktop proof.
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
import socket
import unittest

import test_v801_tidy_up as tidy
import test_v804_saved_twice as twice


class Helpers(twice.SavedTwiceHelpers):
    def without_model(self, f, message=None):
        V = f.core.V if hasattr(f.core, 'V') else __import__('memory_v61')
        text = V.MODEL_ABSENT if message is None else message

        def absent(texts, identity, timeout):
            raise V.PMError('PROVIDER_UNAVAILABLE', text)
        f.core.provider = absent
        return V

    def vector_jobs(self, f):
        return self.query(f, "SELECT state,attempts,available_at_ms,last_error_json FROM pm_jobs WHERE kind='embedding' AND target_json NOT LIKE '%\"id\":\"REQ-%'")

    def saved_without_model(self, message=None):
        f = self.fresh(1, True); V = self.without_model(f, message)
        saved = f.core.execute('commit_memory', f.h.source_request(f, task_fence=f.fence)); self.assertTrue(saved['ok'], saved)
        f.source_receipt = f.last_receipt = saved['receipt_id']; self.drain(f, saved['receipt_id']); self.call(f, capture=True)
        return f, V


class ARequestWithoutASearchModel(Helpers):
    def test_it_is_finished_and_the_vector_is_owed(self):
        f, _ = self.saved_without_model()
        job = self.vector_jobs(f)[0]
        self.assertEqual((job['state'], job['attempts']), ('retry_wait', 0), 'no try is used up')
        done = self.complete_now(f); self.assertTrue(done['ok'], done); self.drain(f, done['receipt_id'])
        data = self.read(f); self.assertEqual(data['completion_state'], 'completed', data.get('reason'))
        seen = next(iter(self.observed(f).values()))
        self.assertEqual((seen['status'], seen['vectors_owed']), ('verified', 1))
        self.assertEqual({j['effect'] for j in seen['jobs']['items'] if j['kind'] == 'embedding'}, {'owed_until_this_computer_has_a_search_model'})

    def test_once_the_model_is_there_the_vector_is_made(self):
        f = self.fresh(1, True); working = f.core.provider; self.without_model(f)
        saved = f.core.execute('commit_memory', f.h.source_request(f, task_fence=f.fence)); self.assertTrue(saved['ok'], saved)
        self.drain(f, saved['receipt_id']); f.core.provider = working
        self.corrupt(f.core.db, "UPDATE pm_jobs SET available_at_ms=0 WHERE kind='embedding' AND state='retry_wait'")   # ten minutes later
        self.drain(f, saved['receipt_id'])
        self.assertEqual([j['state'] for j in self.vector_jobs(f)], ['succeeded'])

    def test_a_model_that_only_did_not_answer_in_time_is_waited_for(self):
        f, _ = self.saved_without_model('Provider did not return a complete vector batch.')
        self.assertGreaterEqual(self.vector_jobs(f)[0]['attempts'], 1)
        out = self.complete_now(f); self.assertFalse(out['ok'], out); self.assertEqual(out['error']['code'], 'COMPLETION_EVIDENCE_INCOMPLETE')

    def test_a_project_that_requires_search_by_meaning_still_waits(self):
        f, V = self.saved_without_model()
        job = {'kind': 'embedding', 'state': 'retry_wait', 'last_error_json': json.dumps({'code': 'PROVIDER_UNAVAILABLE', 'message': V.MODEL_ABSENT})}
        self.assertTrue(V.vector_owed(job, {'embeddings_enabled': True}, 'auto'))
        for mode, enabled, state in (('required', True, 'retry_wait'), ('auto', False, 'retry_wait'), ('auto', True, 'failed'), ('auto', True, 'running')):
            self.assertFalse(V.vector_owed(dict(job, state=state), {'embeddings_enabled': enabled}, mode))
        self.assertFalse(V.vector_owed(dict(job, last_error_json=None), {'embeddings_enabled': True}, 'auto'))


class ATidyUpPassWithoutASearchModel(Helpers):
    def test_the_pass_saves_and_ends(self):
        f = self.in_pass(2, provider=True); self.without_model(f)
        out = self.dispose(f, [self.promote(f.items[0]), self.choice(f.items[1], 'kept_provisional')]); self.assertTrue(out['ok'], out)
        self.assertTrue(out['data']['saved']['read_back_verified'], out['data']['saved'])
        ended = self.end(f); self.assertTrue(ended['ok'], ended); self.assertEqual(ended['data']['counts']['promoted'], 1)


class IsTheModelHere(unittest.TestCase):
    def ask(self, handler):
        import memory_db as L
        server = HTTPServer(('127.0.0.1', 0), handler); threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        return L.embedding_absent('http://127.0.0.1:%d' % server.server_port, 'small-model')

    @staticmethod
    def answers(status, body):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                raw = json.dumps(body).encode(); self.send_response(status); self.send_header('Content-Length', str(len(raw))); self.end_headers(); self.wfile.write(raw)

            def log_message(self, *a):
                pass
        return Handler

    def test_nobody_listens(self):
        import memory_db as L
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0)); port = s.getsockname()[1]
        self.assertTrue(L.embedding_absent('http://127.0.0.1:%d' % port, 'small-model'))

    def test_the_service_has_other_models_only(self):
        self.assertTrue(self.ask(self.answers(200, {'models': [{'name': 'another:latest'}]})))

    def test_the_service_has_it_or_gives_no_certain_answer(self):
        self.assertFalse(self.ask(self.answers(200, {'models': [{'name': 'small-model:latest'}]})))
        self.assertFalse(self.ask(self.answers(404, {'error': 'another kind of server'})))
        self.assertFalse(self.ask(self.answers(200, {'unexpected': True})))


del tidy
