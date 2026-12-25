# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Episode ledger tests use only disposable stores and synthetic host events."""
import contextlib
import copy
import json
import sqlite3
import unittest
import uuid
from test_v620_m1 import M1Fixture
import test_v650_watch as watch_cases
from memory_v65_episodes import observe
from memory_v65_episode_store import persist,read_cursor,pending_resets,record_reset
from memory_v65_schema import ensure


class EpisodeStoreTests(M1Fixture):
    def setup_episode(self):
        b=watch_cases.WatchTests();self.addCleanup(b.doCleanups)
        f=b.ready_watch();b.observe(f)
        f.watch=self.query(f,'SELECT * FROM pm65_watch',plane='continuity')[0]
        return f

    @contextlib.contextmanager
    def tx(self,f,commit=True):
        with contextlib.closing(sqlite3.connect(f.memory/'runtime/continuity.sqlite')) as conn:
            conn.execute('PRAGMA foreign_keys=ON');conn.execute('BEGIN IMMEDIATE')
            ensure(conn)
            try:
                yield conn
                if commit:conn.commit()
                else:conn.rollback()
            except BaseException:
                conn.rollback();raise

    def decision(self,f,previous,name):
        return observe(previous,{'event':name,'turn_id':'fixture-turn','trigger':'auto'},
            {},watch_key=f.watch['watch_key'],now_ms=100)

    def reservation(self,f,episode):
        return {'api_version':2,'request_id':str(uuid.uuid4()),'operation_id':episode['reset_operation_id'],
            **{k:f.watch[k] for k in ('project_id','store_epoch','host_session_key','agent_id','task_run_id')},
            'context_generation':0,'previous_context_generation':0,
            'observed_host_generation':episode['seq'],'reason':'compaction','deadline_ms':10000}

    def confirmed(self,f):
        key=f.watch['watch_key'];a=self.decision(f,{},'PreCompact')
        with self.tx(f) as conn:persist(conn,key,{},a,{},now_ms=100)
        b=self.decision(f,a['state'],'PostCompact')
        request=self.reservation(f,b['episodes'][0])
        with self.tx(f) as conn:
            persist(conn,key,a['state'],b,{b['reset_episode_ids'][0]:request},now_ms=101)
        return b,request

    def test_pending_reservation_survives_restart_and_real_reset_replays_once(self):
        f=self.setup_episode();decision,request=self.confirmed(f);key=f.watch['watch_key']
        first=f.core.execute('context_reset',request);self.assertTrue(first['ok'],first)
        with self.tx(f) as conn:
            pending=pending_resets(conn,key)
            self.assertEqual(pending[0]['request'],request)
        # Crash simulation: durable reset committed, continuity acknowledgement absent.
        second=f.core.execute('context_reset',pending[0]['request'])
        self.assertTrue(second['ok'],second);self.assertTrue(second['replayed'])
        self.assertEqual(first['receipt_id'],second['receipt_id'])
        with self.tx(f) as conn:
            record_reset(conn,key,decision['reset_episode_ids'][0],second,now_ms=102)
            self.assertEqual(pending_resets(conn,key),[])
            self.assertEqual(read_cursor(conn,key)['latest_episode']['reset_receipt_id'],first['receipt_id'])
            self.assertEqual(read_cursor(conn,key)['latest_episode']['state'],'recovering')
        row=self.query(f,'SELECT context_generation FROM pm_task_runs WHERE task_run_id=?',
            (f.watch['task_run_id'],))[0]
        self.assertEqual(row['context_generation'],1)

    def test_pending_episode_never_reserves_or_executes_a_reset(self):
        f=self.setup_episode();key=f.watch['watch_key'];before=self.sqlstate(f)['durable']
        a=self.decision(f,{},'PreCompact')
        with self.tx(f) as conn:
            persist(conn,key,{},a,{},now_ms=100)
            self.assertEqual(pending_resets(conn,key),[])
            self.assertTrue(json.loads(conn.execute('SELECT state_json FROM pm65_watch WHERE watch_key=?',(key,)).fetchone()[0])['episode_pending'])
        self.assertEqual(self.sqlstate(f)['durable'],before)

    def test_transaction_rollback_and_stale_cursor_leave_state_intact(self):
        f=self.setup_episode();key=f.watch['watch_key'];before=self.sqlstate(f)
        a=self.decision(f,{},'PreCompact')
        with self.tx(f,commit=False) as conn:persist(conn,key,{},a,{},now_ms=100)
        self.assertEqual(before,self.sqlstate(f))
        with self.tx(f) as conn:persist(conn,key,{},a,{},now_ms=100)
        saved=self.sqlstate(f)
        with self.assertRaisesRegex(ValueError,'cursor changed'):
            with self.tx(f) as conn:persist(conn,key,{},a,{},now_ms=100)
        self.assertEqual(saved,self.sqlstate(f))

    def test_foreign_reset_and_changed_reservation_are_refused(self):
        f=self.setup_episode();key=f.watch['watch_key'];a=self.decision(f,{},'PreCompact')
        with self.tx(f) as conn:persist(conn,key,{},a,{},now_ms=100)
        b=self.decision(f,a['state'],'PostCompact');episode=b['episodes'][0]
        request=self.reservation(f,episode);request['host_session_key']='codex:foreign'
        before=self.sqlstate(f)
        with self.assertRaisesRegex(ValueError,'Reset owner differs'):
            with self.tx(f) as conn:persist(conn,key,a['state'],b,{episode['episode_id']:request},now_ms=101)
        self.assertEqual(before,self.sqlstate(f))

    def test_request_overtaken_is_atomic_with_confirmation(self):
        f=self.setup_episode();key=f.watch['watch_key']
        with self.tx(f) as conn:
            conn.execute("""INSERT INTO pm65_checkpoint_requests
                (request_id,watch_key,operation_id,state,context_generation,active_request_json,created_ms,updated_ms)
                VALUES(?,?,?,'delivered',0,'{}',1,1)""",('CPREQ-fixture',key,str(uuid.uuid4())))
        self.confirmed(f)
        self.assertEqual(self.query(f,'SELECT state FROM pm65_checkpoint_requests',plane='continuity'),[{'state':'overtaken'}])
        state=json.loads(self.query(f,'SELECT state_json FROM pm65_watch',plane='continuity')[0]['state_json'])
        self.assertEqual(state['compaction_checkpoint_marker']['request_id'],'CPREQ-fixture')
        self.assertTrue(state['reset_pending'])

    def test_reserved_reset_cannot_be_rewritten_after_commit(self):
        f=self.setup_episode();decision,request=self.confirmed(f);key=f.watch['watch_key']
        changed=copy.deepcopy(request);changed['request_id']=str(uuid.uuid4())
        before=self.sqlstate(f)
        with self.assertRaisesRegex(ValueError,'reservation is immutable'):
            with self.tx(f) as conn:
                persist(conn,key,read_cursor(conn,key),decision,
                    {decision['reset_episode_ids'][0]:changed},now_ms=102)
        self.assertEqual(before,self.sqlstate(f))

    def test_wrong_receipt_and_generation_do_not_acknowledge_reset(self):
        f=self.setup_episode();decision,request=self.confirmed(f);key=f.watch['watch_key']
        result=f.core.execute('context_reset',request);self.assertTrue(result['ok'],result)
        for field,value in [('operation_id',str(uuid.uuid4())),('store_epoch','foreign')]:
            bad=copy.deepcopy(result);bad[field]=value
            with self.assertRaises(ValueError):
                with self.tx(f) as conn:record_reset(conn,key,decision['reset_episode_ids'][0],bad,now_ms=102)
        bad=copy.deepcopy(result);bad['data']['context_generation']=2
        with self.assertRaises(ValueError):
            with self.tx(f) as conn:record_reset(conn,key,decision['reset_episode_ids'][0],bad,now_ms=102)
        with self.tx(f) as conn:self.assertEqual(len(pending_resets(conn,key)),1)

    def test_same_receipt_replay_cannot_regress_recovered_state(self):
        f=self.setup_episode();decision,request=self.confirmed(f);key=f.watch['watch_key']
        result=f.core.execute('context_reset',request);eid=decision['reset_episode_ids'][0]
        with self.tx(f) as conn:
            record_reset(conn,key,eid,result,now_ms=102)
            conn.execute("UPDATE pm65_compaction_episodes SET state='recovered' WHERE episode_id=?",(eid,))
        before=self.sqlstate(f)
        with self.tx(f) as conn:record_reset(conn,key,eid,result,now_ms=103)
        self.assertEqual(before,self.sqlstate(f))


if __name__=='__main__':unittest.main()
