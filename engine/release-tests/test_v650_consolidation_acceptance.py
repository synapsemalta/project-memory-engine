# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Cross-component S6 acceptance in disposable stores, not native proof."""
import unittest
from test_v620_m1 import M1Fixture
import test_v650_consolidation_follow_up as follow
import test_v620_m2_capture as captures


class ConsolidationAcceptanceTests(M1Fixture):
    for _name, _fn in vars(follow.ConsolidationFollowUpTests).items():
        if callable(_fn) and not _name.startswith('test_'): locals()[_name] = _fn

    def test_C4_changed_instructions_reject_invalid_origins_and_promote_only_reconciled_item(self):
        f = self.fresh(3); original = f.saved; items = list(f.items)
        original_bytes = self.query(f, 'SELECT payload_json,payload_sha256 FROM checkpoints WHERE checkpoint_id=?',
            (original['data']['checkpoint_id'],), plane='continuity')
        cap = captures.CaptureTests(); self.addCleanup(cap.doCleanups)
        current = f.h.current(f)['request']; body = cap.body(f, rid=f.active_request_id)
        body['objective'] = 'Keep only the first observation; reject the second and supersede the third. Preserve their history.'
        body['required_outputs'] = current['required_outputs']; body['completion_conditions'] = current['completion_conditions']
        cap.capture(f, mode='revise', rid=f.active_request_id, body=body, task_fence=f.fence)
        self.prepare(f)
        self.assertEqual(f.identity['context_generation'], 0)
        current_ref = f.h.current(f)['ref']
        self.assertNotEqual(current_ref['intent_revision'], original['data']['active_request_ref']['intent_revision'])
        cloned = f.core.execute('rebind_task_checkpoint', self.base(f, checkpoint_id=original['data']['checkpoint_id'], confirmed=True))
        self.assertFalse(cloned['ok'], cloned); self.assertEqual(cloned['error']['code'], 'STALE_REQUEST')
        choices = [{**{k: item[k] for k in ('checkpoint_id', 'payload_sha256', 'origin_key')},
            'expected_revision': item.get('decision_revision', 0), 'disposition': disposition,
            'reason': 'Explicit current fixture AI review of changed instructions.'}
            for item, disposition in zip(items[1:], ('rejected', 'superseded'))]
        reviewed = f.core.execute('consolidation_disposition', self.base(f, items=choices))
        self.assertTrue(reviewed['ok'], reviewed)
        f.items = items[:1]; self.begin(f); anchor = self.anchor(f, f.items)
        self.assertEqual(anchor['data']['active_request_ref'], current_ref)
        f.planned = self.plan(f, f.items, anchor, prefix='RECONCILED')
        promoted = f.core.execute('promote_task_checkpoint', self.promotion(f, f.planned))
        self.assertTrue(promoted['ok'], promoted)
        out = self.follow(f); self.assertTrue(out['data']['read_back_verified'], out)
        self.prepare(f)
        end = f.core.execute('consolidation_end', self.base(f, pass_id=f.pass_id, disposition='done', reason='Valid observation read back; invalid origins held in history.'))
        self.assertTrue(end['ok'], end)
        states = self.query(f, "SELECT origin_key,disposition FROM pm65_consolidation_items WHERE checkpoint_id=? AND category='candidate'",
            (original['data']['checkpoint_id'],), plane='continuity')
        self.assertEqual({row['origin_key']: row['disposition'] for row in states},
            {items[0]['origin_key']: 'read_back', items[1]['origin_key']: 'rejected', items[2]['origin_key']: 'superseded'})
        self.assertEqual(len(self.query(f, 'SELECT * FROM checkpoint_promotions')), 1)
        self.assertEqual(original_bytes, self.query(f, 'SELECT payload_json,payload_sha256 FROM checkpoints WHERE checkpoint_id=?',
            (original['data']['checkpoint_id'],), plane='continuity'))
        links = self.query(f, 'SELECT origin_key FROM pm65_consolidation_anchor_items WHERE anchor_id=?',
            (anchor['data']['checkpoint_id'],), plane='continuity')
        self.assertEqual(links, [{'origin_key': items[0]['origin_key']}])


if __name__ == '__main__': unittest.main()
