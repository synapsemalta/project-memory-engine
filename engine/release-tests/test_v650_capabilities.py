# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Synthetic command/SDK fixtures for passive admission; no native qualification."""
import copy
import contextlib
import json
import sqlite3
import unittest
import uuid
from unittest import mock
from test_v620_m1 import M1Fixture
import test_v650_watch as watch_cases
from memory_v65_capabilities import CommandHookObservation, latest_rows


def role_fingerprint():
    from test_v650_qualification import fixture_fingerprint
    from memory_v65_compat import digest
    value=fixture_fingerprint();value['components']['engine_version']=__import__('memory_v62').VERSION
    value['sha256']=digest(value['components'])
    return value


class CapabilityTests(M1Fixture):
    def setup_passive(self):
        b=watch_cases.WatchTests();self.addCleanup(b.doCleanups);f=b.ready_watch()
        with (f.memory/'config.yaml').open('a') as out:out.write('  v65_scheduler_enabled: true\n')
        f.m1_helper.ready(f)
        self.observation={'fingerprint':role_fingerprint(),
            'active_versions':{'available':True},
            'integration':{'integration_observation_complete':True,'hook_entries_present':True}}
        for path in ('memory_v65_watch_scheduler.current_fingerprint',):
            patch=mock.patch(path,side_effect=lambda *a,**k:copy.deepcopy(self.observation));patch.start();self.addCleanup(patch.stop)
        # This is an explicit synthetic command-path observation. A native save
        # with no observed hook runtime cannot establish the runtime pairing.
        self.post(f,b,tool='memory_health_status')
        return f,b

    def post(self,f,b,*,command=True,tool='Bash'):
        req=b.hook_request(f,tool=tool)
        if command:f.core.pm65_command_observation=CommandHookObservation(
            f.identity2['host_session_key'],'root','PostToolUse',req['event_id'])
        else:f.core.__dict__.pop('pm65_command_observation',None)
        try:out=f.core.execute('hook_event',req)
        finally:f.core.__dict__.pop('pm65_command_observation',None)
        self.assertTrue(out['ok'],out)
        return req,out['data']

    def save(self,f,b,*,native=True,created=None):
        f.core.native_request_identity=({'thread_id':'m1-fixture-chat','turn_id':'synthetic-turn'} if native else None)
        req=b.checkpoint(f,created) if created else f.m1_helper.checkpoint_request(f)
        # Scope this override to the write. A persistent patch would be captured
        # by other dynamically imported modules and leak into later test classes.
        with mock.patch('memory_v65_fingerprint.current',side_effect=lambda *a,**k:copy.deepcopy(self.observation)):
            out=f.core.execute('checkpoint_task',req)
        self.assertTrue(out['ok'],out)
        return out

    def rows(self,f):
        return self.query(f,'SELECT capability,state,fingerprint_sha256,evidence_json FROM pm65_compat_evidence',plane='continuity')

    def test_ordinary_native_save_admits_only_observed_components_and_keeps_meter_floor(self):
        f,b=self.setup_passive()
        for _ in range(5):
            _,data=self.post(f,b);self.assertFalse(data['checkpoint_due'])
        saved=self.save(f,b)
        self.assertEqual(saved['data']['checkpoint_transport_observation']['source'],'sdk_request_context')
        _,data=self.post(f,b,tool='memory_checkpoint_task')
        expected={'toolgap','checkpoint_readback','mcp_connection','native_identity','hook_execution'}
        self.assertEqual(set(data['capabilities_observed_in_use']),expected)
        self.assertTrue(all(x['state']=='verified_in_use' for x in self.rows(f)))
        self.assertNotIn('meter',{x['capability'] for x in self.rows(f)})
        self.assertNotIn('model_visible_delivery',{x['capability'] for x in self.rows(f)})
        self.assertFalse(data['native_host_qualified'])
        # The meter deliberately under-reports. Its unverified readings cannot
        # postpone the now-observed five-tool fallback on this fingerprint.
        later=f.core.now()+60001;f.core.clock=lambda:later
        b.sample(f,10020)
        for _ in range(5):_,data=self.post(f,b)
        self.assertTrue(data['checkpoint_due'],data)
        self.assertEqual(data['trigger_reason'],'provisional_meter_toolgap')
        self.assertEqual(data['capability_evidence']['meter'],'unverified')
        self.assertTrue(data['capability_evidence']['toolgap_verified'])

    def test_request_echo_adds_delivery_only_after_matching_native_readback(self):
        f,b=self.setup_passive()
        for _ in range(5):self.post(f,b)
        self.save(f,b);self.post(f,b,tool='memory_checkpoint_task')
        later=f.core.now()+60001;f.core.clock=lambda:later
        b.sample(f,10020)
        for _ in range(5):_,data=self.post(f,b)
        created=data['request_created'];self.assertIsNotNone(created)
        self.save(f,b,created=created)
        _,data=self.post(f,b,tool='memory_checkpoint_task')
        self.assertIn('model_visible_delivery',data['capabilities_observed_in_use'])
        self.assertFalse(data['native_host_qualified'])
        self.assertTrue(all(x['state']!='qualified' for x in self.rows(f)))

    def test_early_native_save_calibrates_without_moving_saved_progress(self):
        f,b=self.setup_passive()
        saved=self.save(f,b)
        _,data=self.post(f,b,tool='memory_checkpoint_task')
        self.assertNotIn('toolgap',data['capabilities_observed_in_use'])
        baseline=json.loads(self.query(f,'SELECT state_json FROM pm65_watch',plane='continuity')[0]['state_json'])
        later=f.core.now()+60001;f.core.clock=lambda:later
        b.sample(f,10020)
        for _ in range(5):_,data=self.post(f,b)
        self.assertIn('toolgap',data['capabilities_observed_in_use'])
        state=json.loads(self.query(f,'SELECT state_json FROM pm65_watch',plane='continuity')[0]['state_json'])
        self.assertEqual(state['last_verified'],baseline['last_verified'])
        self.assertEqual(state['last_verified_ms'],baseline['last_verified_ms'])
        # Only a fresh meter sample after the original save may set this baseline.
        self.assertEqual(state['u_ref'],10020)
        self.assertEqual(state['tool_gap'],5)
        self.assertEqual(len(self.query(f,"SELECT * FROM pm_continuity_receipts WHERE operation_type='checkpoint_task'",plane='continuity')),1)
        _,data=self.post(f,b)
        self.assertTrue(data['checkpoint_due'],data)
        self.assertEqual(data['trigger_reason'],'provisional_meter_toolgap')
        self.assertEqual(data['last_verified']['checkpoint_id'],saved['data']['checkpoint_id'])
        self.assertEqual(data['capabilities_observed_in_use'],[])

    def test_early_save_without_native_receipt_cannot_calibrate_later(self):
        f,b=self.setup_passive();self.save(f,b,native=False)
        self.post(f,b,tool='memory_checkpoint_task')
        for _ in range(7):_,data=self.post(f,b)
        self.assertFalse(data['checkpoint_due'])
        self.assertEqual(self.rows(f),[])

    def test_early_save_recalibration_does_not_accept_a_new_fingerprint(self):
        f,b=self.setup_passive();self.save(f,b)
        self.post(f,b,tool='memory_checkpoint_task')
        before=self.rows(f);self.observation['fingerprint']['sha256']='b'*64
        for _ in range(7):_,data=self.post(f,b)
        self.assertFalse(data['checkpoint_due'])
        self.assertFalse(data['capability_evidence']['toolgap_verified'])
        self.assertEqual(self.rows(f),before)

    def test_missing_sdk_checkpoint_never_admits_fallback(self):
        f,b=self.setup_passive()
        for _ in range(6):self.post(f,b)
        saved=self.save(f,b,native=False)
        self.assertNotIn('checkpoint_transport_observation',saved['data'])
        _,data=self.post(f,b,tool='memory_checkpoint_task')
        self.assertEqual(data['capabilities_observed_in_use'],[])
        self.assertEqual(self.rows(f),[])

    def test_optional_observer_failure_preserves_guarded_checkpoint_and_has_no_pass(self):
        f,b=self.setup_passive()
        f.core.native_request_identity={'thread_id':'m1-fixture-chat','turn_id':'synthetic-turn'}
        with mock.patch('memory_v65_fingerprint.current',side_effect=OSError('fixture observation unavailable')):
            out=f.core.execute('checkpoint_task',f.m1_helper.checkpoint_request(f))
        self.assertTrue(out['ok'],out);self.assertTrue(out['continuity_committed'])
        self.assertNotIn('checkpoint_transport_observation',out['data'])
        self.assertTrue(any(w.get('code')=='CAPABILITY_OBSERVATION_UNAVAILABLE' for w in out['warnings'] if isinstance(w,dict)))

    def test_portable_json_hook_observations_cannot_prove_command_counter(self):
        f,b=self.setup_passive()
        for _ in range(6):self.post(f,b,command=False)
        self.save(f,b)
        _,data=self.post(f,b,command=False,tool='memory_checkpoint_task')
        self.assertEqual(data['capabilities_observed_in_use'],[])
        self.assertEqual(self.rows(f),[])

    def test_public_json_cannot_claim_transport_or_command_origin(self):
        f,b=self.setup_passive();before=self.sqlstate(f)
        cp=f.m1_helper.checkpoint_request(f);cp['checkpoint_transport_observation']={'source':'sdk_request_context'}
        out=f.core.execute('checkpoint_task',cp)
        self.assertFalse(out['ok']);self.assertEqual(out['error']['code'],'VALIDATION_ERROR')
        hook=b.hook_request(f);hook['command_origin']=True
        out=f.core.execute('hook_event',hook)
        self.assertFalse(out['ok']);self.assertEqual(out['error']['code'],'VALIDATION_ERROR')
        self.assertEqual(before,self.sqlstate(f))

    def test_unknown_version_or_config_never_becomes_verified(self):
        for field in ('version','config'):
            with self.subTest(field=field):
                f,b=self.setup_passive()
                if field=='version':self.observation['active_versions']['available']=False
                else:self.observation['integration']['integration_observation_complete']=False
                for _ in range(5):self.post(f,b)
                self.save(f,b);_,data=self.post(f,b,tool='memory_checkpoint_task')
                self.assertEqual(data['capabilities_observed_in_use'],[])

    def test_changed_fingerprint_does_not_inherit_old_counter_or_checkpoint_evidence(self):
        f,b=self.setup_passive()
        for _ in range(5):self.post(f,b)
        self.save(f,b);self.post(f,b,tool='memory_checkpoint_task')
        before=self.rows(f);self.assertTrue(before)
        self.observation['fingerprint']['sha256']='b'*64;b.sample(f,10020)
        for _ in range(6):_,data=self.post(f,b)
        self.assertFalse(data['checkpoint_due'])
        self.assertFalse(data['capability_evidence']['toolgap_verified'])
        self.assertEqual(self.rows(f),before)

    def test_readonly_health_does_not_record_a_capability_pass(self):
        f,b=self.setup_passive()
        for _ in range(5):self.post(f,b)
        self.save(f,b);before=self.sqlstate(f)
        out=self.api(f,'health_status',budget={'max_bytes':32768})
        self.assertTrue(out['ok'],out)
        self.assertEqual(before,self.sqlstate(f))

    def test_meter_reference_needs_local_native_readback_and_a_fresh_sample(self):
        from test_v650_qualification import fixture_fingerprint
        from memory_v65_qualification import FORMAT,digest,meter_dependencies
        for fresh in (False,True):
            with self.subTest(fresh=fresh):
                f,b=self.setup_passive();self.observation['fingerprint']=role_fingerprint()
                value={'format':FORMAT,'entries':[{'capability':'meter','coverage':'native_disposable_single_cycle',
                    'dependencies':meter_dependencies(self.observation['fingerprint']),
                    'proof':{'audit_sha256':'b'*64,'trace_sha256':'c'*64,'candidate_manifest_sha256':'d'*64}}]}
                value['sha256']=digest(value)
                folder=f.memory/'references';folder.mkdir(exist_ok=True)
                (folder/'COMPATIBILITY-EVIDENCE.json').write_text(json.dumps(value))
                for _ in range(5):self.post(f,b)
                self.assertEqual(self.rows(f),[])  # A reference alone grants no pass.
                self.save(f,b)
                if fresh:b.sample(f,10020)
                _,data=self.post(f,b,tool='memory_checkpoint_task')
                self.assertEqual('meter' in data['capabilities_observed_in_use'],fresh)
                self.assertFalse(data['native_host_qualified'])

    def test_long_evidence_history_cannot_hide_current_meter_or_later_failure(self):
        f,b=self.setup_passive();self.post(f,b)
        # Seed only this temporary fixture's diagnostic table. Production has
        # no public JSON operation that can supply a qualification row.
        with contextlib.closing(sqlite3.connect(f.memory/'runtime/continuity.sqlite')) as conn:
            conn.row_factory=sqlite3.Row
            key=self.observation['fingerprint']['sha256']
            rows=[(key,'meter','old-proof','qualified','{}',1)]
            rows.extend((key,'toolgap','noise-'+str(i),'verified_in_use','{}',i+2) for i in range(1000))
            conn.executemany('INSERT INTO pm65_compat_evidence VALUES(?,?,?,?,?,?)',rows);conn.commit()
            observed=latest_rows(conn,key,('meter','toolgap'),include_history=True)
            self.assertLessEqual(len(observed),4)
            self.assertEqual(next(r for r in observed if r['capability']=='meter')['state'],'qualified')
            conn.execute('INSERT INTO pm65_compat_evidence VALUES(?,?,?,?,?,?)',(key,'meter','failed-now','unavailable','{}',2000));conn.commit()
        _,data=self.post(f,b)
        self.assertEqual(data['capability_evidence']['meter'],'unavailable')
        self.assertTrue(data['capability_evidence']['toolgap_verified'])

    def test_bounded_event_history_and_restart_keep_recent_dedupe(self):
        f,b=self.setup_passive()
        for _ in range(260):req,data=self.post(f,b,command=False)
        self.assertEqual(len(self.query(f,'SELECT event_id FROM pm65_event_dedupe',plane='continuity')),256)
        self.assertEqual(len(self.query(f,'SELECT event_id FROM pm65_host_observations',plane='continuity')),64)
        before=self.sqlstate(f);f.core._close_direct_readers()
        fresh=f.module.Core(f.core.L,str(f.db),direct_io=True);self.addCleanup(fresh._close_direct_readers)
        replay=fresh.execute('hook_event',req)
        self.assertTrue(replay['ok'],replay);self.assertTrue(replay['data']['deduplicated_event'])
        self.assertEqual(before,self.sqlstate(f))

    def test_duplicate_event_across_fingerprint_update_is_still_one_observation(self):
        f,b=self.setup_passive();req,_=self.post(f,b)
        before=self.sqlstate(f);self.observation['fingerprint']['sha256']='b'*64
        repeated=f.core.execute('hook_event',req)
        self.assertTrue(repeated['ok']);self.assertTrue(repeated['data']['deduplicated_event'])
        self.assertEqual(before,self.sqlstate(f))


if __name__=='__main__':unittest.main()
