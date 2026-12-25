# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Existing portable-notice flow for an actually received user-role goal input.

Synthetic SDK identities and disposable stores only. No new authority mechanism,
host hook, fake human confirmation or production guard change is introduced.
"""
from test_v620_m1 import M1Fixture
import test_routine_save_641 as routine_save


class GoalNoticeTests(M1Fixture):
    def setup_goal(self):
        helper=routine_save.RoutineSaveTests();self.addCleanup(helper.doCleanups)
        f=helper.ready();helper.native(f,turn='fixture-original-user-turn')
        return helper,f

    def prepare(self,helper,f,turn):
        helper.native(f,turn=turn,capture=False)
        return f.core.execute('prepare_context',helper.prepare_request(f,input_mode='current_request'))

    def goal_notice(self,helper,f):
        # This fixture represents an actual received role=user goal.internal_context
        # item. Absence of a hook alone never justifies manufacturing an input.
        request=helper.notice(f,observation={
            'task_run_id':f.identity['task_run_id'],'worktree_id':'WT-main',
            'context_generation':f.identity['context_generation'],
            'turn_id':'fixture-automatic-goal-turn','content_available':True})
        request['notice']['event_kind']='user_message'
        out=f.core.execute('request_notice',request);self.assertTrue(out['ok'],out)
        capture=helper.capture_request(f,mode='no_request_change',
            capture_provenance={'mode':'agent_interpretation',
                'source_ref':'fixture:received-goal.internal_context:user-role:automatic-not-human-approval'},
            reason='An actually received automated continuation repeats the existing user goal; no intent or permission change.')
        return request,capture

    def test_exact_goal_role_capture_rebinds_channel_without_changing_intent_or_claiming_human_approval(self):
        h,f=self.setup_goal()
        first=self.prepare(h,f,'fixture-original-user-turn');self.assertTrue(first['ok'],first)
        old_context=first['data']['context_id'];before=self.request_versions(f)
        refused=self.prepare(h,f,'fixture-automatic-goal-turn')
        self.assertEqual(refused['error']['code'],'CURRENT_REQUEST_CAPTURE_REQUIRED')
        notice,capture=self.goal_notice(h,f)
        saved=f.core.execute('request_capture',capture);self.assertTrue(saved['ok'],saved)
        self.assertEqual(self.request_versions(f),before,'No goal, scope, constraint or semantic request record was rewritten.')
        event=self.query(f,'SELECT * FROM pm_input_events WHERE event_id=?',(notice['notice']['event_id'],))[0]
        self.assertEqual(event['host'],'portable');self.assertEqual(event['identity_namespace'],'portable-explicit-v1')
        self.assertIsNone(event['native_event_id'])
        prepared=self.prepare(h,f,'fixture-automatic-goal-turn');self.assertTrue(prepared['ok'],prepared)
        data=prepared['data']
        self.assertTrue(data['current_request_bound']);self.assertTrue(data['mutation_ready'])
        self.assertFalse(data['current_input_confirmed']);self.assertFalse(data['unseen_host_queue_verified'])
        self.assertFalse(data['external_action_authorized'])
        f.source_context=old_context
        stale=f.core.execute('commit_memory',h.source_request(f))
        self.assertFalse(stale['ok']);self.assertFalse(stale['durable_committed'])
        f.source_context=data['context_id']
        committed=f.core.execute('commit_memory',h.source_request(f))
        self.assertTrue(committed['ok'],committed);self.assertTrue(committed['durable_committed'])

    def test_new_pending_human_input_still_blocks_after_only_the_known_goal_item_is_classified(self):
        h,f=self.setup_goal();h.native(f,turn='fixture-automatic-goal-turn',capture=False)
        notice,capture=self.goal_notice(h,f)
        correction=h.notice(f,observation={'task_run_id':f.identity['task_run_id']})
        correction['notice']['event_kind']='user_correction'
        self.assertTrue(f.core.execute('request_notice',correction)['ok'])
        status=h.status(f)['data']
        capture.update(expected_input_revision=status['input_revision'],
            expected_binding_revision=status['binding_revision'],pending_set_sha256=status['pending_set_sha256'],
            pending_event_ids=[notice['notice']['event_id']],classify_subset=True)
        out=f.core.execute('request_capture',capture);self.assertTrue(out['ok'],out)
        blocked=self.prepare(h,f,'fixture-automatic-goal-turn')
        self.assertEqual(blocked['error']['code'],'REQUEST_CAPTURE_PENDING')
        self.assertFalse(blocked['data']['mutation_ready'])

    def test_no_received_input_does_not_acquire_a_current_context(self):
        h,f=self.setup_goal()
        before=self.sqlstate(f)
        out=self.prepare(h,f,'fixture-automatic-goal-turn')
        self.assertEqual(out['error']['code'],'CURRENT_REQUEST_CAPTURE_REQUIRED')
        self.assertFalse(out['data']['mutation_ready'])
        self.assertEqual(before,self.sqlstate(f))

    def request_versions(self,f):
        return self.query(f,"SELECT * FROM pm_versions WHERE record_id LIKE 'REQ-%' ORDER BY record_id,version")
