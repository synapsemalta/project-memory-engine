# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.1: fixes from live tests on the Mac. Disposable stores only.

LIVE-TEST-9 (Codex): a checkpoint was refused with a bare "Invalid reference
fields." for text in source_refs; a finished request showed as
"completion_pending" in past requests, so the recall chat read raw chat logs.
LIVE-TEST-10 (Claude Code): the agent had to derive its own host_session_key, and
a warning said hooks were not observed while they ran.
"""
import json
import unittest
import uuid

from test_v620_m1 import M1Fixture
import test_v620_m2_full_recovery as recovery_cases
import test_v650_auto_binding as binding_cases
import test_v650_consolidation_completion as completion_cases
import test_v650_recovery_package as package_cases
import test_saved_search as search_cases
from memory_v65_mcp_health import attach_report


def borrow(source, names=None):
    """Copy a fixture class's helpers without inheriting its tests."""
    return {name: fn for name, fn in vars(source).items()
            if callable(fn) and not name.startswith('test_') and (names is None or name in names)}


class ReferenceErrors(M1Fixture):
    locals().update(borrow(completion_cases.ConsolidationCompletionTests))

    def test_text_in_source_refs_names_the_field_and_the_expected_shape(self):
        f = self.fresh(2)
        self.prepare(f)
        cp = recovery_cases.FullRecoveryTests.checkpoint_request(f.h, f)
        cp.update(task_fence=f.fence)
        cp['payload']['source_refs'] = ['codex:current-turn']
        out = f.core.execute('checkpoint_task', cp)
        self.assertFalse(out['ok'], out)
        self.assertEqual(out['error']['code'], 'VALIDATION_ERROR')
        self.assertIn('source_refs[0]', out['error']['message'])
        self.assertIn('"kind"', out['error']['message'])
        self.assertEqual(out['error']['details']['field'], 'source_refs[0]')
        self.assertEqual(out['error']['details']['expected_item'],
                         {'kind': '<record kind>', 'id': '<record id>', 'version': '<integer>'})
        cp['payload']['source_refs'] = []
        cp['operation_id'] = str(uuid.uuid4())
        saved = f.core.execute('checkpoint_task', cp)
        self.assertTrue(saved['ok'], saved)

    def test_a_list_that_is_not_a_list_names_the_field_too(self):
        f = self.fresh(1)
        with self.assertRaises(Exception) as caught:
            f.core._refs('not-a-list', field='dependencies')
        self.assertEqual(caught.exception.details['field'], 'dependencies')
        self.assertIn('Invalid dependencies', str(caught.exception))


class PastRequestCompletion(M1Fixture):
    locals().update(borrow(completion_cases.ConsolidationCompletionTests))
    locals().update(borrow(search_cases.SavedSearchTests, {'search_request', 'search'}))

    def request_item(self, f, rid):
        row = self.query(f, "SELECT payload_json FROM pm_versions WHERE kind='task' AND record_id=? "
                            'ORDER BY version DESC LIMIT 1', (rid,))[0]
        summary = (json.loads(row['payload_json']).get('content') or {}).get('summary') or ''
        words = [w for w in summary.replace('.', ' ').split() if len(w) > 4][:3]
        out = self.search(f, query=' '.join(words), intent='auto')
        self.assertTrue(out['ok'], out)
        items = {x['request_id']: x for x in (out['data'].get('past_requests') or {}).get('items', [])}
        self.assertIn(rid, items, out['data'].get('past_requests'))
        return items[rid], out['data']['past_requests']['about']

    def test_a_finished_request_reads_as_completed_in_history(self):
        f = self.source_done()
        rid = self.query(f, 'SELECT active_request_id FROM pm_request_bindings WHERE task_run_id=?',
                         (f.identity['task_run_id'],))[0]['active_request_id']
        done = f.core.execute('request_complete', self.complete(f, consolidation='deferred'))
        self.assertTrue(done['ok'], done)
        before, _ = self.request_item(f, rid)
        self.assertEqual(before['lifecycle'], 'completing', before)
        self.drain(f, done['receipt_id'])
        after, about = self.request_item(f, rid)
        self.assertEqual(after['lifecycle'], 'completed', after)
        self.assertEqual(after['completion_receipt_id'], done['receipt_id'])
        self.assertIn('lifecycle "completed" means', about)

    def test_an_unfinished_request_keeps_its_saved_lifecycle(self):
        f = self.source_done()
        rid = self.query(f, 'SELECT active_request_id FROM pm_request_bindings WHERE task_run_id=?',
                         (f.identity['task_run_id'],))[0]['active_request_id']
        item, _ = self.request_item(f, rid)
        self.assertNotIn(item['lifecycle'], ('completed', 'completing'), item)
        self.assertNotIn('completion_receipt_id', item)


class ChatIdentityInNotice(M1Fixture):
    locals().update(borrow(binding_cases.AutomaticBindingTests))

    def test_the_capture_notice_names_this_chats_exact_identity(self):
        f = self.fresh()
        log = f.memory.parent / 'rollout-real.jsonl'
        log.write_text('{}\n', encoding='utf-8')
        out = self.command(f, transcript_path=str(log))
        self.assertIn('host_session_key codex:chat-a', out['message'])
        self.assertIn('agent_id root', out['message'])


class PromptChatLogFlags(M1Fixture):
    def test_prompt_observation_keeps_booleans_about_the_chat_log_never_the_path(self):
        helper = package_cases.RecoveryPackageTests()
        self.addCleanup(helper.doCleanups)
        f = helper.fresh(no_meter=True)
        missing = str(f.root / 'never-written-transcript.jsonl')
        f.lifecycle.command(f, 'UserPromptSubmit', 'flag-prompt', transcript_path=missing,
                            message_id='flag-message', prompt='Continue the same fixture task.')
        rows = self.query(f, "SELECT metadata_json FROM pm65_host_observations WHERE event_name='UserPromptSubmit' "
                             'ORDER BY rowid', plane='continuity')
        self.assertTrue(rows)
        meta = json.loads(rows[-1]['metadata_json'])
        self.assertEqual(meta['chat_log'], {'path_given': True, 'absolute': True, 'exists': False})
        self.assertNotIn('never-written-transcript', rows[-1]['metadata_json'])


class UnconfirmedHookWarning(unittest.TestCase):
    def warnings(self, report):
        return attach_report({'ok': True, 'data': {}, 'warnings': []}, report, 'request_status', {})['warnings']

    def test_unconfirmed_is_not_reported_as_missing_hooks(self):
        (warning,) = self.warnings({'state': 'unavailable', 'reason': 'hooks_not_observed_unconfirmed',
                                    'observation_scope': 'This server process only'})
        self.assertIn('unconfirmed for this chat', warning)
        self.assertIn('save checkpoints yourself', warning.lower().replace('Save', 'save'))
        self.assertNotIn('automatic checkpointing unavailable', warning)

    def test_exact_identity_silence_keeps_the_plain_reason(self):
        (warning,) = self.warnings({'state': 'unavailable', 'reason': 'hooks_not_observed'})
        self.assertIn('hooks_not_observed', warning)


if __name__ == '__main__':
    unittest.main()
