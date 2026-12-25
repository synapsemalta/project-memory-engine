# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""LIVE-TEST-4: the first prompt after compaction got no capture notice.

Right after compaction Codex has not yet written a usage sample, so recovery
runs on the small no-meter allowance. The card used part of it, then the hook's
own notice inspection (never shown to the model) was billed and refused, so the
visible "capture required" notice was dropped and the prompt went unobserved.
Disposable stores and labelled synthetic host input only.
"""
import unittest
from test_v620_m1 import M1Fixture
import test_v650_recovery_package as package_cases


class PromptAfterCompactionTests(M1Fixture):
    def fresh(self,**kw):
        helper=package_cases.RecoveryPackageTests();self.addCleanup(helper.doCleanups)
        f=helper.fresh(**kw);f.package_helper=helper
        f.missing=str(f.root/'not-yet-written-transcript.jsonl')
        return f

    def deliveries(self,f):
        rows=self.query(f,'SELECT * FROM pm65_recovery_deliveries ORDER BY rowid',plane='continuity')
        self.rows=[(r['recovery_id'][-6:],r['operation'],r['state'],r['payload_bytes']) for r in rows]
        return [r['operation'] for r in rows]

    def test_card_then_first_prompt_notice_both_fit_the_no_meter_allowance(self):
        # The fixture's first hook after compaction runs without a usage sample
        # and delivers the card on the no-meter allowance.
        f=self.fresh(no_meter=True)
        self.assertEqual(self.deliveries(f),['hook_recovery_card'])
        ledger=f.package_helper.ledger(f)
        self.assertEqual(__import__('json').loads(ledger['allowance_json'])['basis'],'meter_unavailable')
        out=f.lifecycle.command(f,'UserPromptSubmit','first-prompt',transcript_path=f.missing,
            message_id='first-prompt-message',prompt='Continue the same fixture task.')
        self.assertIn('CAPTURE REQUIRED',out['message'] or '',out)
        self.assertNotIn('PROJECT MEMORY RECOVERY\n',out['message'])
        operations=self.deliveries(f)
        self.assertEqual(operations,['hook_recovery_card','hook_input_notice'],self.rows)
        ledger=f.package_helper.ledger(f)
        self.assertLessEqual(ledger['charged_bytes'],__import__('json').loads(ledger['allowance_json'])['max_bytes'])
        # The prompt is observed like any other hook event.
        observed=self.query(f,"SELECT event_name FROM pm65_host_observations WHERE event_name='UserPromptSubmit'",plane='continuity')
        self.assertTrue(observed)

    def test_exhausted_allowance_still_never_emits_an_unaccounted_notice(self):
        f=self.fresh(post_used=200000)
        out=f.lifecycle.command(f,'UserPromptSubmit','no-room-input',
            message_id='no-room-message',prompt='Continue the same fixture task.')
        self.assertIsNone(out['message'])
        self.assertNotIn('notice_status',self.deliveries(f))
        self.assertEqual(len(self.query(f,"SELECT * FROM pm_input_events WHERE state='pending'")),1)
        self.assertEqual(self.query(f,'SELECT baseline_required FROM pm_task_runs')[0]['baseline_required'],1)



class ResumeBudgetTests(unittest.TestCase):
    def test_resume_task_defaults_to_the_full_bound(self):
        import memory_v62_recovery as recovery
        self.assertNotIn('resume_task',recovery.READ_DEFAULT_OPERATIONS)
        self.assertIn('expand_records',recovery.READ_DEFAULT_OPERATIONS)


if __name__=='__main__':
    unittest.main()
