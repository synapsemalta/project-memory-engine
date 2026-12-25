# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Configurable consolidation bounds in disposable stores; no native proof."""
import json
import re
import unittest
import uuid
from test_v620_m1 import M1Fixture
import test_v650_consolidation_batches as batches
import test_v650_consolidation_follow_up as follow
import test_v650_consolidation_schedule as scheduling


class ConsolidationConfigTests(M1Fixture):
    for _name, _fn in vars(batches.ConsolidationBatchTests).items():
        if callable(_fn) and not _name.startswith('test_'): locals()[_name] = _fn
    corrupt = follow.ConsolidationFollowUpTests.corrupt

    def option(self, f, key, value):
        path = f.memory/'config.yaml'; text = path.read_text()
        pattern = r'^  '+re.escape(key)+r':.*\n?'
        line = '' if value is None else '  '+key+': '+str(value)+'\n'
        if re.search(pattern, text, re.M): text = re.sub(pattern, lambda m: line, text, flags=re.M)
        elif line: text += line
        path.write_text(text)

    def begin_request(self, f): return self.base(f, origins=self.refs(f.items))

    def raw_plan(self, f, *, items=None, anchor=None):
        items = f.items if items is None else items; anchor = f.saved if anchor is None else anchor
        targets = [{'kind': 'task', 'id': 'POLICY-'+str(i)} for i in range(len(items))]
        return self.base(f, pass_id=f.pass_id, anchor_id=anchor['data']['checkpoint_id'],
            payload_sha256=anchor['data']['payload_sha256'],
            items=[{'action': 'create', **target, 'expected_version': 0, 'content': {'summary': 'Weekly batch 21–27 September 2026'}} for target in targets],
            output_records={'batch-manifest': targets}, origin_records={item['origin_key']: [target] for item, target in zip(items, targets)})

    def test_default_thirty_origins_refuses_a_larger_pass_without_partial_registration(self):
        # 8.1.0: 30 notes a pass, 10 a call (it was 10, so a long chat needed a pass for every call)
        f = self.fresh(31); before = self.sqlstate(f)
        out = f.core.execute('consolidation_begin', self.begin_request(f))
        self.assertFalse(out['ok'], out); self.assertEqual(out['error']['code'], 'CONSOLIDATION_PASS_LIMIT')
        self.assertEqual(before, self.sqlstate(f))

    def test_explicit_forty_item_pass_keeps_default_review_and_batch_ceiling_separate(self):
        f = self.fresh(40, max_items_per_pass=40); out = self.begin(f)
        self.assertEqual(out['data']['limits'], {'format': 1, 'max_items_per_pass': 40, 'max_batches_per_pass': 3})
        self.assertEqual(out['data']['origin_count'], 40)
        req = self.base(f, items=[{**{k: item[k] for k in ('checkpoint_id', 'payload_sha256', 'origin_key')},
            'expected_revision': 0, 'disposition': 'kept_provisional', 'reason': 'Synthetic review.'} for item in f.items[:11]])
        refused = f.core.execute('consolidation_disposition', req)
        self.assertFalse(refused['ok'], refused); self.assertEqual(refused['error']['code'], 'VALIDATION_ERROR')

    def test_raising_batch_setting_does_not_expand_an_existing_pass(self):
        f = self.fresh(2); self.option(f, 'consolidation_max_batches_per_pass', 1); self.prepare(f)
        self.begin(f); first = self.plan(f, f.items[:1])
        promoted = f.core.execute('promote_task_checkpoint', self.promotion(f, first)); self.assertTrue(promoted['ok'], promoted)
        self.option(f, 'consolidation_max_batches_per_pass', 3); self.prepare(f)
        anchor = self.anchor(f, f.items[1:]); before = self.sqlstate(f)
        refused = f.core.execute('consolidation_plan', self.raw_plan(f, items=f.items[1:], anchor=anchor))
        self.assertFalse(refused['ok'], refused); self.assertEqual(refused['error']['code'], 'CONSOLIDATION_PASS_LIMIT')
        self.assertEqual(before, self.sqlstate(f))
        status = self.base(f, pass_id=f.pass_id); status.pop('operation_id'); status.pop('active_request_ref'); status.pop('task_fence')
        observed = f.core.execute('consolidation_status', status); self.assertTrue(observed['ok'], observed)
        self.assertEqual(observed['data']['pass']['limits']['max_batches_per_pass'], 1)

    def test_tightening_items_blocks_planning_but_allows_explicit_deferral(self):
        f = self.fresh(3); self.begin(f)
        self.option(f, 'consolidation_max_items_per_pass', 2); self.prepare(f)
        before = self.sqlstate(f); out = f.core.execute('consolidation_plan', self.raw_plan(f))
        self.assertFalse(out['ok'], out); self.assertEqual(out['error']['code'], 'CONSOLIDATION_PASS_LIMIT')
        self.assertEqual(before, self.sqlstate(f))
        ended = f.core.execute('consolidation_end', self.base(f, pass_id=f.pass_id, disposition='deferred', reason='Current item limit tightened.'))
        self.assertTrue(ended['ok'], ended)
        f.items = f.items[:2]; self.begin(f)

    def test_invalid_settings_refuse_new_passes_and_public_reader_reports_warnings(self):
        f = self.fresh(1)
        for key, values in [('consolidation_min_checkpoints', ['true', 0, 33, '2.5']),
                            ('consolidation_max_items_per_pass', [0, 129, '-2']),
                            ('consolidation_max_batches_per_pass', [0, 4, 'false'])]:
            for value in values:
                with self.subTest(key=key, value=value):
                    self.option(f, key, value); before = self.sqlstate(f)
                    out = f.core.execute('consolidation_begin', self.begin_request(f))
                    self.assertFalse(out['ok'], out); self.assertEqual(out['error']['code'], 'INVALID_CONSOLIDATION_CONFIG')
                    self.assertEqual(before, self.sqlstate(f))
                    self.assertTrue(any(key in warning for warning in f.core.L.continuity_config(str(f.memory))['_warnings']))
                    self.option(f, key, None)

    def test_late_policy_changes_roll_back_begin_and_plan_bookkeeping(self):
        for mode in ('consolidation_begin', 'consolidation_plan'):
            with self.subTest(mode=mode):
                f = self.fresh(2)
                if mode == 'consolidation_plan': self.begin(f)
                req = self.begin_request(f) if mode == 'consolidation_begin' else self.raw_plan(f)
                before = self.sqlstate(f); changed = []
                def alter(name, core, details):
                    if name == 'pm65_consolidation_control_written':
                        changed.append(True); self.option(f, 'consolidation_max_items_per_pass', 1)
                f.core.fault_hook = alter
                try: out = f.core.execute(mode, req)
                finally: f.core.fault_hook = None
                self.assertTrue(changed); self.assertFalse(out['ok'], out)
                self.assertEqual(out['error']['code'], 'CONSOLIDATION_POLICY_CHANGED')
                self.assertEqual(before, self.sqlstate(f))

    def test_changed_policy_after_planning_refuses_source_effect_and_preserves_receipt_repair(self):
        f = self.fresh(3); self.begin(f); planned = self.plan(f)
        req = self.promotion(f, planned)
        self.option(f, 'consolidation_max_items_per_pass', 2); self.prepare(f)
        req.update(context_id=f.source_context)
        versions = self.query(f, 'SELECT * FROM pm_versions')
        out = f.core.execute('promote_task_checkpoint', req)
        self.assertFalse(out['ok'], out); self.assertEqual(out['error']['code'], 'CONSOLIDATION_PASS_LIMIT')
        self.assertEqual(versions, self.query(f, 'SELECT * FROM pm_versions'))
        self.option(f, 'consolidation_max_items_per_pass', 'invalid')
        repaired = self.repair(f, planned)
        self.assertEqual(repaired['data']['state'], 'stale')
        self.assertTrue(repaired['data']['operation_status_checked'])

    def test_policy_change_at_final_source_boundary_rolls_back_the_durable_effect(self):
        f = self.fresh(2); self.begin(f); planned = self.plan(f); req = self.promotion(f, planned)
        versions = self.query(f, 'SELECT * FROM pm_versions'); changed = []
        def alter(name, core, details):
            if name == 'm2_source_before_commit':
                changed.append(True); self.option(f, 'consolidation_max_batches_per_pass', 2)
        f.core.fault_hook = alter
        try: out = f.core.execute('promote_task_checkpoint', req)
        finally: f.core.fault_hook = None
        self.assertTrue(changed); self.assertFalse(out['ok'], out)
        self.assertEqual(out['error']['code'], 'CONSOLIDATION_POLICY_CHANGED')
        self.assertFalse(out['durable_committed']); self.assertEqual(versions, self.query(f, 'SELECT * FROM pm_versions'))
        self.assertEqual(self.query(f, 'SELECT * FROM checkpoint_promotions'), [])
        repaired = self.repair(f, planned); self.assertEqual(repaired['data']['state'], 'stale')

    def test_existing_begin_receipt_replays_under_invalid_current_limits(self):
        f = self.fresh(2); req = self.begin_request(f)
        one = f.core.execute('consolidation_begin', req); self.assertTrue(one['ok'], one)
        self.option(f, 'consolidation_max_items_per_pass', 'invalid'); before = self.sqlstate(f)
        again = f.core.execute('consolidation_begin', {**req, 'request_id': str(uuid.uuid4())})
        self.assertTrue(again['ok'], again); self.assertEqual(one['receipt_id'], again['receipt_id'])
        self.assertEqual(before, self.sqlstate(f))

    def test_legacy_pass_keeps_original_bounds_until_an_explicit_override(self):
        f = self.fresh(11, max_items_per_pass=128); begin = self.begin(f)
        row = self.query(f, 'SELECT result_json FROM pm_continuity_receipts WHERE receipt_id=?', (begin['receipt_id'],), plane='continuity')[0]
        result = json.loads(row['result_json']); result['data'].pop('limits'); result['data'].pop('limits_sha256')
        self.corrupt(f.core.cdb, 'UPDATE pm_continuity_receipts SET result_json=? WHERE receipt_id=?',
                     (f.module.canonical(result), begin['receipt_id']))
        self.option(f, 'consolidation_max_items_per_pass', None); self.prepare(f)
        planned = self.plan(f)
        self.assertEqual(planned['batch']['batch_no'], 1)
        self.repair(f, planned); self.option(f, 'consolidation_max_items_per_pass', 10); self.prepare(f)
        anchor = self.anchor(f, f.items); out = f.core.execute('consolidation_plan', self.raw_plan(f, anchor=anchor))
        self.assertFalse(out['ok'], out); self.assertEqual(out['error']['code'], 'CONSOLIDATION_PASS_LIMIT')

    def test_configured_checkpoint_threshold_and_prompt_limits_are_used(self):
        h = scheduling.ConsolidationScheduleTests(); self.addCleanup(h.doCleanups); f = h.fresh()
        self.option(f, 'consolidation_min_checkpoints', 2)
        self.option(f, 'consolidation_max_items_per_pass', 4)
        self.option(f, 'consolidation_max_batches_per_pass', 1); h.prepare(f)
        h.staged(f, 2); _, out = h.post(f)
        self.assertTrue(out['consolidation_schedule']['offered'], out)
        self.assertEqual(out['consolidation_schedule']['trigger_reason'], 'configured_checkpoint_threshold')
        self.assertIn('At most 4 notes a pass, 10 a call, 1 call(s) that save', out['message'])     # 8.0.1: the offer's new words
        self.assertLessEqual(len(out['message'].encode()), 2000)

    def test_existing_642_configuration_bytes_are_not_rewritten_for_new_defaults(self):
        f = self.fresh(1); directory = f.root/'legacy-configuration'; directory.mkdir()
        defaults = f.core.L.CONTINUITY_DEFAULTS
        text = '# Existing project configuration 🔧\ncontinuity:\n' + ''.join(
            '  '+key+': '+f.core.L._yaml_value(value)+'\n' for key, value in defaults.items()
            if key not in f.core.L.CONTINUITY_OPTIONAL_DEFAULTS)
        path = directory/'config.yaml'; path.write_text(text, encoding='utf-8'); before = path.read_bytes()
        self.assertFalse(f.core.L.ensure_continuity_config(str(directory)))
        self.assertEqual(before, path.read_bytes())
        config = f.core.L.continuity_config(str(directory))
        expected = {'consolidation_min_checkpoints': 3,
                    'consolidation_max_items_per_pass': 30,
                    'consolidation_max_batches_per_pass': 3}
        self.assertEqual({key: config[key] for key in expected}, expected)
        self.assertEqual(config['_warnings'], [])


if __name__ == '__main__': unittest.main()
