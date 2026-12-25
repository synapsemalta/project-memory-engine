# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.0.1: the checkpoint the hook asks for saves in one call.

A checkpoint request tells a chat to send the note alone as payload (the short form) together with the request's
checkpoint_request_id and operation_id. In 8.0.0 that exact call was refused with IO_ERROR and saved nothing,
because the link to the checkpoint request read the request reference from the call, which the short form
leaves out. The link now uses the reference the engine filled in.
- The short form with a checkpoint request saves, is linked to its request and is verified by the next hook event.
- The request row records the reference the checkpoint was saved with.
- The long form still saves; a retry of the same short call saves once.
- A short form that names another chat's checkpoint request is still refused and saves nothing.
- The hook's own words ask for exactly this call.
Disposable stores and labelled synthetic host input only.
"""
import json
import uuid

from test_v620_m1 import SCRIPTS
import test_v650_watch as watch_cases

NOTE = {'payload_version': 3, 'objective': 'Sort the harbour ledger', 'current_subtask': 'Compare the totals',
        'exact_next_action': 'Open the March sheet', 'last_completed': 'January and February agree'}


class ShortFormWithACheckpointRequest(watch_cases.WatchTests):
    for _name in [n for n in dir(watch_cases.WatchTests) if n.startswith('test')]:   # only this file's tests
        locals()[_name] = None

    def short(self, f, created):
        request = self.checkpoint(f, created, payload=dict(NOTE))
        request.pop('active_request_ref')            # the note alone: the engine fills in the request and the scope
        return request

    def rows(self, f):
        return self.query(f, 'SELECT state, checkpoint_id, active_request_json FROM pm65_checkpoint_requests',
                          plane='continuity')

    def saved_and_verified(self, f, created, request):
        saved = f.core.execute('checkpoint_task', request)
        self.assertTrue(saved['ok'], saved)
        self.assertTrue(saved['continuity_committed'])
        self.assertEqual(saved['data']['checkpoint_request_id'], created['request_id'])
        _, observed = self.observe(f, tool='mcp__project_memory__memory_checkpoint_task')
        self.assertEqual(observed['last_verified']['checkpoint_id'], saved['data']['checkpoint_id'])
        self.assertFalse(observed['checkpoint_due'])
        rows = self.rows(f)
        self.assertEqual([r['state'] for r in rows], ['verified'])
        self.assertEqual(rows[0]['checkpoint_id'], saved['data']['checkpoint_id'])
        # The request row records the reference that was actually saved.
        self.assertEqual(json.loads(rows[0]['active_request_json']), saved['data']['active_request_ref'])
        return saved

    def test_the_call_the_hook_asks_for_saves(self):
        f = self.ready_watch()
        created = self.due(f)
        saved = self.saved_and_verified(f, created, self.short(f, created))
        stored = self.query(f, 'SELECT payload_json FROM checkpoints WHERE checkpoint_id=?',
                            (saved['data']['checkpoint_id'],), plane='continuity')[0]
        payload = json.loads(stored['payload_json'])
        self.assertEqual(payload['objective'], NOTE['objective'])
        self.assertEqual(payload['active_request_ref'], saved['data']['active_request_ref'])

    def test_the_long_form_still_saves(self):
        f = self.ready_watch()
        created = self.due(f)
        self.saved_and_verified(f, created, self.checkpoint(f, created))

    def test_the_same_short_call_again_saves_once(self):
        f = self.ready_watch()
        created = self.due(f)
        request = self.short(f, created)
        first = f.core.execute('checkpoint_task', request)
        self.assertTrue(first['ok'], first)
        again = f.core.execute('checkpoint_task', {**request, 'request_id': str(uuid.uuid4())})
        self.assertTrue(again['ok'], again)
        self.assertEqual(again['data']['checkpoint_id'], first['data']['checkpoint_id'])
        self.assertEqual(self.query(f, 'SELECT COUNT(*) AS n FROM checkpoints', plane='continuity')[0]['n'], 1)
        self.assertEqual([r['state'] for r in self.rows(f)], ['saved'])

    def test_a_wrong_operation_id_is_still_refused_and_saves_nothing(self):
        f = self.ready_watch()
        created = self.due(f)
        request = self.short(f, created)
        request['operation_id'] = str(uuid.uuid4())
        refused = f.core.execute('checkpoint_task', request)
        self.assertFalse(refused['ok'], refused)
        self.assertEqual(refused['error']['code'], 'OPERATION_MISMATCH')
        self.assertEqual(self.query(f, 'SELECT COUNT(*) AS n FROM checkpoints', plane='continuity')[0]['n'], 0)
        self.assertNotIn('saved', [r['state'] for r in self.rows(f)])

    def test_an_unknown_checkpoint_request_is_still_refused(self):
        f = self.ready_watch()
        created = self.due(f)
        request = self.short(f, created)
        request['checkpoint_request_id'] = 'CPREQ-' + str(uuid.uuid4())
        refused = f.core.execute('checkpoint_task', request)
        self.assertFalse(refused['ok'], refused)
        self.assertEqual(refused['error']['code'], 'CHECKPOINT_REQUEST_NOT_FOUND')
        self.assertEqual(self.query(f, 'SELECT COUNT(*) AS n FROM checkpoints', plane='continuity')[0]['n'], 0)

    def test_the_hooks_words_ask_for_exactly_this_call(self):
        scheduler = (SCRIPTS / 'memory_v65_watch_scheduler.py').read_text(encoding='utf-8')
        self.assertIn('Send the note alone as payload', scheduler)
        self.assertIn('checkpoint_request_id', scheduler)
        watch = (SCRIPTS / 'memory_v65_watch.py').read_text(encoding='utf-8')
        # The link never reads the reference straight from the call again.
        self.assertNotIn("control.r['active_request_ref']", watch)


if __name__ == '__main__':
    import unittest
    unittest.main()
