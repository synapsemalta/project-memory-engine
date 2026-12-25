# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Episode algorithm fixtures, not native lifecycle evidence."""
import copy
import json
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'codex-skills-folder/project-memory/scripts'))
from memory_v65_episodes import observe


class EpisodeTests(unittest.TestCase):
    def setUp(self):
        self.state={};self.now=0;self.seq=0;self.used=100000;self.marker=None;self.file='fixture-file'

    def step(self,name,*,used=None,marker=False,available=True,source=None,blocked=False,readable=True):
        if used is not None:self.seq+=1;self.used=used
        if marker is not False:self.marker=marker
        self.now+=1
        meter={'available':available,'fresh':available,
            'sample':{'sequence':self.seq,'used_tokens':self.used} if available else None,
            'cursor':{'file_identity':self.file} if readable else None,'caught_up':readable,
            'last_compaction_offset':self.marker}
        out=observe(self.state,{'event':name,'turn_id':'same-turn','source':source,
            'trigger':'auto','blocked_by_own_hook':blocked},meter,watch_key='fixture-watch',now_ms=self.now)
        self.state=out['state']
        return out

    def test_K1_two_compactions_in_same_turn_and_duplicate_signals(self):
        self.step('PostToolUse',used=100000)
        a=self.step('PreCompact');self.assertTrue(a['episode_pending']);self.assertEqual(a['reset_episode_ids'],[])
        self.step('PreCompact')
        one=self.step('PostCompact',used=10000,marker=100)
        self.assertEqual(len(one['reset_episode_ids']),1);first=one['reset_episode_ids'][0]
        op=self.state['latest_episode']['reset_operation_id']
        for name,source in [('PostCompact',None),('SessionStart','compact'),('PreCompact',None)]:
            self.assertEqual(self.step(name,source=source)['reset_episode_ids'],[])
        self.step('PostToolUse',used=120000)
        self.step('PreCompact')
        two=self.step('PostCompact',used=11000,marker=200)
        self.assertEqual(self.state['sequence'],2);self.assertNotEqual(first,two['reset_episode_ids'][0])
        self.assertNotEqual(op,self.state['latest_episode']['reset_operation_id'])
        self.assertEqual(self.state['latest_episode']['turn_ref'],'same-turn')

    def test_restart_round_trip_preserves_pending_identity_and_reset_uuid(self):
        self.step('PreCompact',used=100000)
        before=copy.deepcopy(self.state);self.state=json.loads(json.dumps(self.state))
        out=self.step('PostCompact',used=10000,marker=100)
        self.assertEqual(out['reset_episode_ids'],[before['latest_episode']['episode_id']])
        self.assertEqual(self.state['latest_episode']['reset_operation_id'],before['latest_episode']['reset_operation_id'])

    def test_pre_only_never_requests_reset_and_fresh_work_aborts_it(self):
        self.step('PreCompact',used=100000)
        out=self.step('PostToolUse',used=101000)
        self.assertEqual(out['reset_episode_ids'],[]);self.assertFalse(out['recovery_due'])
        self.assertEqual(self.state['latest_episode']['state'],'not_completed')
        self.assertEqual(out['request_transition'],'delivered')

    def test_marker_alone_confirms_and_later_companion_does_not_repeat(self):
        self.step('PostToolUse',used=100000)
        out=self.step('Meter',available=False,marker=100)
        self.assertEqual(len(out['reset_episode_ids']),1)
        self.assertEqual(self.state['latest_episode']['signals']['Marker'],1)
        self.assertEqual(self.step('PostCompact',available=False)['reset_episode_ids'],[])

    def test_initial_historical_marker_and_rotated_file_do_not_reset(self):
        self.assertEqual(self.step('PostToolUse',marker=100)['reset_episode_ids'],[])
        self.file='rotated-file'
        self.assertEqual(self.step('Meter',marker=200)['reset_episode_ids'],[])
        self.assertEqual(self.state['sequence'],0)

    def test_pending_marker_then_new_pre_is_two_distinct_episodes(self):
        self.step('PreCompact',used=100000)
        old=self.state['latest_episode']['episode_id']
        out=self.step('PreCompact',marker=100,available=False)
        self.assertEqual(out['reset_episode_ids'],[old])
        self.assertTrue(out['episode_pending']);self.assertEqual(self.state['sequence'],2)
        self.assertEqual([e['state'] for e in out['episodes']],['confirmed','pending'])

    def test_completion_without_pre_requires_noncontradictory_activity(self):
        self.step('PostToolUse',used=100000)
        self.step('PostCompact',used=10000,marker=100)
        self.step('PostToolUse',used=11000)
        late=self.step('PostCompact')
        self.assertEqual(late['reset_episode_ids'],[]);self.assertEqual(self.state['sequence'],1)
        next_one=self.step('PostCompact',used=1000,marker=200)
        self.assertEqual(len(next_one['reset_episode_ids']),1);self.assertEqual(self.state['sequence'],2)

    def test_unobservable_pending_is_stale_after_three_events_without_reset(self):
        self.step('PreCompact',available=False,readable=False)
        for name in ('PostToolUse','UserPromptSubmit','Stop'):
            out=self.step(name,available=False,readable=False)
        self.assertEqual(self.state['latest_episode']['state'],'unconfirmed_stale')
        self.assertFalse(out['recovery_due']);self.assertEqual(out['reset_episode_ids'],[])

    def test_unobservable_completion_is_labelled_inferred(self):
        self.step('PreCompact',available=False,readable=False)
        out=self.step('PostCompact',available=False,readable=False)
        self.assertTrue(self.state['latest_episode']['inferred'])
        self.assertEqual(len(out['reset_episode_ids']),1)

    def test_startup_resolves_pending_with_marker_or_as_not_completed(self):
        for marker in (None,100):
            self.setUp();self.step('PreCompact',used=100000)
            pending=self.state['latest_episode']['episode_id']
            out=self.step('SessionStart',source='startup',marker=marker,available=False)
            old=next(ep for ep in out['episodes'] if ep['episode_id']==pending)
            self.assertEqual(old['state'],'confirmed' if marker else 'not_completed')
            self.assertEqual(self.state['latest_episode']['state'],'confirmed')
            self.assertEqual(len(out['reset_episode_ids']),1)
            self.assertEqual(out['reset_episode_ids'][0]==pending,bool(marker))

    def test_resume_and_fork_keep_context_and_only_resolve_a_pending_compaction(self):
        # A restored chat still has its own history: no new episode or reset,
        # unless the transcript shows a compaction completed meanwhile.
        for source in ('resume','fork'):
            for marker in (None,100):
                self.setUp();self.step('PreCompact',used=100000)
                pending=self.state['latest_episode']['episode_id']
                out=self.step('SessionStart',source=source,marker=marker,available=False)
                self.assertEqual(self.state['latest_episode']['episode_id'],pending)
                self.assertEqual(self.state['latest_episode']['state'],'confirmed' if marker else 'not_completed')
                self.assertEqual(out['reset_episode_ids'],[pending] if marker else [])
                self.assertEqual(out['recovery_due'],bool(marker))
            self.setUp();self.step('PostToolUse',used=300000)
            out=self.step('SessionStart',source=source,used=300500)
            self.assertNotIn('latest_episode',self.state);self.assertEqual(out['reset_episode_ids'],[])
            self.assertFalse(out['recovery_due'])
            self.assertEqual(self.step('SessionStart',source='resume',available=False)['reset_episode_ids'],[])

    def test_own_manual_block_has_no_reset_and_cannot_be_revived_by_duplicate(self):
        out=self.step('PreCompact',blocked=True)
        self.assertEqual(self.state['latest_episode']['state'],'blocked')
        self.assertFalse(out['episode_pending']);self.assertFalse(out['recovery_due'])
        self.assertEqual(self.step('PostCompact')['reset_episode_ids'],[])

    def test_decisions_do_not_mutate_input_and_refuse_foreign_watch(self):
        self.step('PreCompact')
        before=copy.deepcopy(self.state)
        with self.assertRaises(ValueError):
            observe(self.state,{'event':'PostCompact'},{},watch_key='other',now_ms=100)
        self.assertEqual(self.state,before)
        observe(self.state,{'event':'PostCompact'},{},watch_key='fixture-watch',now_ms=100)
        self.assertEqual(self.state,before)


if __name__=='__main__':unittest.main()
