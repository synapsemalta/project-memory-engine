# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""LIVE-TEST-2 regression: a task lease must not break the chat's own hooks.

A held lease (hooks never carry the agent's fence) or a released lease (no
owner, no expiry) refused every hook with FENCE_EXPIRED, so tool events were
lost and a compaction produced no episode, reset or recovery card.
"""
import sqlite3
import time
import unittest
import uuid
from test_v620_m1 import M1Fixture
import test_v650_lifecycle as lifecycle


class HookLeaseTests(M1Fixture):
    for _name,_fn in vars(lifecycle.LifecycleTests).items():
        if callable(_fn) and not _name.startswith('test_'):locals()[_name]=_fn

    def set_lease(self,f,*,owner,fence,expires):
        task=self.query(f,'SELECT task_id FROM pm_task_runs WHERE task_run_id=?',(f.identity['task_run_id'],))[0]['task_id']
        conn=sqlite3.connect(str(f.db))
        try:
            conn.create_function('pm_write_authorized',0,lambda:1)
            conn.create_function('pm_writer_api_version',0,lambda:2)
            conn.execute('INSERT OR REPLACE INTO pm_leases(task_id,owner_task_run_id,fence,expires_at_ms,updated_at_ms) VALUES(?,?,?,?,?)',
                         (task,owner,fence,expires,int(time.time()*1000)))
            conn.commit()
        finally:conn.close()

    def assert_hooks_and_compaction_work(self,f,b):
        b.sample(f,100000)
        out=self.ok(f,'PostToolUse')
        self.assertNotIn('live fence',out.get('message') or '')
        self.ok(f,'PreCompact','pre-lease');self.marker(f);b.sample(f,10000)
        post=self.ok(f,'PostCompact','post-lease')
        self.assertEqual(self.generation(f),1)
        self.assertEqual(len(post['operation_result']['data']['resets']),1)
        rows=self.rows(f);self.assertEqual(len(rows),1);self.assertTrue(rows[0]['reset_receipt_id'])
        self.assertEqual(rows[0]['state'],'recovering')

    def test_released_lease_keeps_hooks_and_compaction_reset(self):
        f,b=self.setup_lifecycle()
        self.set_lease(f,owner=None,fence=2,expires=None)
        self.assert_hooks_and_compaction_work(f,b)

    def test_held_lease_without_hook_fence_keeps_hooks_and_compaction_reset(self):
        f,b=self.setup_lifecycle()
        self.set_lease(f,owner=f.identity['task_run_id'],fence=1,expires=int(time.time()*1000)+3600000)
        self.assert_hooks_and_compaction_work(f,b)

    def test_foreign_owned_lease_keeps_this_chats_hooks_and_compaction_reset(self):
        f,b=self.setup_lifecycle()
        self.set_lease(f,owner='00000000-0000-4000-8000-000000000001',fence=4,expires=int(time.time()*1000)+3600000)
        self.assert_hooks_and_compaction_work(f,b)

    def test_public_reset_cannot_borrow_the_hook_exemption(self):
        f,b=self.setup_lifecycle()
        self.set_lease(f,owner=None,fence=2,expires=None)
        g=self.generation(f)
        out=f.core.execute('context_reset',{'api_version':2,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),
            **f.identity2,'task_run_id':f.identity['task_run_id'],'context_generation':g,'previous_context_generation':g,
            'reason':'compaction','hook_event_identity':{'event_name':'PostCompact','event_id':'forged','trigger':'manual','count':1}})
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'FENCE_EXPIRED')
        self.assertEqual(self.generation(f),g)

    def test_released_lease_still_fences_protected_writes(self):
        f,b=self.setup_lifecycle()
        self.set_lease(f,owner=None,fence=2,expires=None)
        task={'task_id':None,'task_run_id':f.identity['task_run_id']}
        task['task_id']=self.query(f,'SELECT task_id FROM pm_task_runs WHERE task_run_id=?',(task['task_run_id'],))[0]['task_id']
        f.core._supported_durable_schema=8;f.core._supported_continuity_schema=3;f.core._writer_protocol=2
        with f.core.connection(maintenance=True) as conn:
            with self.assertRaises(Exception) as caught:f.core._lease_check(conn,task,fence=2)
        self.assertIn('FENCE_EXPIRED',repr(caught.exception)+str(getattr(caught.exception,'code','')))


if __name__=='__main__':
    unittest.main()
