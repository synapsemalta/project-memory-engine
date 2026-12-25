# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Independent QA source-authority regressions on disposable stores only."""
import json
import unittest
import uuid
from test_v620_m1 import M1Fixture
import test_v620_m2_source_commit as source_cases
import test_v650_episode_store as episode_cases
import test_v650_recovery_guard as guard_cases
import test_v650_recovery_end as end_cases


class PostEndAuthorityTests(M1Fixture):
    def source_fixture(self):
        helper=source_cases.SourceCommitTests();ep=episode_cases.EpisodeStoreTests();guard=guard_cases.RecoveryReadGuardTests()
        for instance in (helper,ep,guard):self.addCleanup(instance.doCleanups)
        f = helper.ready()
        with (f.memory / 'config.yaml').open('a') as stream:
            stream.write('\ncontinuity:\n  v65_recovery_enabled: true\n')
        f.watch = {k: f.identity2[k] for k in ('project_id', 'store_epoch', 'host_session_key', 'agent_id')}
        f.watch['task_run_id'] = f.identity['task_run_id']
        key = f.module.digest(list(f.watch.values()))
        f.watch['watch_key'] = key
        with ep.tx(f) as conn:
            conn.execute('INSERT INTO pm65_watch(watch_key,project_id,store_epoch,host_session_key,agent_id,task_run_id,state_json,updated_ms) VALUES(?,?,?,?,?,?,?,?)',
                         (key, *[f.watch[k] for k in ('project_id', 'store_epoch', 'host_session_key', 'agent_id', 'task_run_id')], '{}', 100))
        decision, request = ep.confirmed(f)
        reset = f.core.execute('context_reset', request)
        assert reset['ok'], reset
        f.episode = decision['reset_episode_ids'][0]
        f.generation = 1
        f.identity['context_generation'] = 1
        with ep.tx(f) as conn:
            episode_cases.record_reset(conn, key, f.episode, reset, now_ms=102)
            state = json.loads(conn.execute('SELECT state_json FROM pm65_watch WHERE watch_key=?', (key,)).fetchone()[0])
            state['recovery_meter'] = {'episode_id': f.episode, 'available': True, 'fresh': True, 'after_episode': True,
                'sample': {'window_tokens': 1000000, 'used_tokens': 10000, 'timestamp_ms': f.core.now()}}
            conn.execute('UPDATE pm65_watch SET state_json=? WHERE watch_key=?', (json.dumps(state), key))
        f.guard = guard
        f.saved = {'data': {'active_request_ref': helper.current(f)['ref']}}
        ended = f.core.execute('recovery_end', end_cases.RecoveryEndTests().request(f))
        assert ended['ok'], ended
        f.source_helper=helper
        return f

    def commit(self,f,cid):
        f.source_context=cid
        return f.core.execute('commit_memory',f.source_helper.source_request(f))

    def test_failed_post_end_prepare_cannot_write_or_expand_even_after_later_success(self):
        f=self.source_fixture()
        def fail(name,core,details):
            if name=='pm65_ended_prepare_ready':raise OSError('Fixture response closure failure')
        f.core.fault_hook=fail
        try:failed=f.guard.prepare(f)
        finally:f.core.fault_hook=None
        self.assertFalse(failed['ok'],failed)
        self.assertEqual(failed['error']['code'],'RECOVERY_DELIVERY_INCOMPLETE')
        old=failed['data']['historical_context_id'];before=self.sqlstate(f)['durable']
        rejected=self.commit(f,old)
        self.assertFalse(rejected['ok'],rejected)
        self.assertEqual(rejected['error']['code'],'RECOVERY_DELIVERY_INCOMPLETE')
        self.assertEqual(before,self.sqlstate(f)['durable'])
        expanded=f.core.execute('expand_records',f.guard.base(f,context_id=old,
            active_request_ref=f.saved['data']['active_request_ref'],refs=[],max_records=0))
        self.assertFalse(expanded['ok'],expanded)
        self.assertEqual(expanded['error']['code'],'RECOVERY_DELIVERY_INCOMPLETE')
        success=f.guard.prepare(f);self.assertTrue(success['ok'],success)
        self.assertFalse(self.commit(f,old)['ok'])
        cid=success['data']['context_id']
        expanded=f.core.execute('expand_records',f.guard.base(f,context_id=cid,
            active_request_ref=f.saved['data']['active_request_ref'],refs=[],max_records=0))
        self.assertTrue(expanded['ok'],expanded)
        committed=self.commit(f,expanded['data']['context_id'])
        self.assertTrue(committed['ok'],committed);self.assertTrue(committed['durable_committed'])

    def test_process_loss_before_closure_does_not_leave_source_authority(self):
        f=self.source_fixture();contexts=[]
        def crash(name,core,details):
            if name=='m2_context_committed':contexts.append(details['context_id'])
            if name=='pm65_ended_prepare_ready':raise SystemExit('Fixture process lost')
        f.core.fault_hook=crash
        try:
            with self.assertRaises(SystemExit):f.guard.prepare(f)
        finally:f.core.fault_hook=None
        self.assertEqual(len(contexts),1);before=self.sqlstate(f)['durable']
        result=self.commit(f,contexts[0]);self.assertFalse(result['ok'],result)
        self.assertEqual(result['error']['code'],'RECOVERY_DELIVERY_INCOMPLETE')
        self.assertEqual(before,self.sqlstate(f)['durable'])

    def test_committed_closure_is_preserved_if_response_is_lost_after_it(self):
        f=self.source_fixture()
        def fail(name,core,details):
            if name=='pm65_ended_prepare_finished':raise OSError('Fixture response lost after closure')
        f.core.fault_hook=fail
        try:failed=f.guard.prepare(f)
        finally:f.core.fault_hook=None
        self.assertFalse(failed['ok'],failed)
        result=self.commit(f,failed['data']['historical_context_id'])
        self.assertTrue(result['ok'],result);self.assertTrue(result['durable_committed'])


if __name__=='__main__':unittest.main()
