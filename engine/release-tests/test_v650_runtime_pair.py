# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Synthetic role observations and disposable stores; no native qualification."""
import copy
import json
import unittest
from unittest import mock
import test_v650_capabilities as capability_cases
from test_v620_m1 import M1Fixture
from memory_v65_compat import digest
from memory_v65_runtime_pair import create, matches, shared, align_health
from memory_v65_health_control import evidence_states
from memory_v65_mcp_health import ServerHealth


def changed(value, field, new):
    result=copy.deepcopy(value);result['components'][field]=new
    result['sha256']=digest(result['components']);return result


class RuntimePairTests(unittest.TestCase):
    def setUp(self):
        self.hook=capability_cases.role_fingerprint()
        self.mcp=changed(self.hook,'interpreter',{'path':'/fixture/mcp/python','version':'3.13.16'})
        self.pair=create(self.hook,self.mcp)

    def test_mixed_roles_keep_both_interpreters_and_full_fingerprint_digests(self):
        self.assertNotEqual(self.hook['sha256'],self.mcp['sha256'])
        self.assertTrue(matches(self.pair,self.hook,'hook',self.mcp))
        self.assertTrue(matches(self.pair,self.mcp,'mcp',self.hook))
        self.assertNotEqual(self.pair['hook_interpreter'],self.pair['mcp_interpreter'])

    def test_same_interpreter_has_an_explicit_pair_too(self):
        pair=create(self.hook,self.hook)
        self.assertTrue(matches(pair,self.hook,'mcp',self.hook))

    def test_each_non_interpreter_dependency_still_invalidates_pairing(self):
        for field in self.hook['components']:
            if field=='interpreter':continue
            with self.subTest(field=field):
                self.assertIsNone(create(self.hook,changed(self.mcp,field,'changed')))
        self.assertIsNone(create(self.hook,changed(self.mcp,'future_dependency','new-value')))

    def test_changed_hook_or_mcp_runtime_cannot_reuse_the_pair(self):
        for role,current,peer in (('hook',self.hook,self.mcp),('mcp',self.mcp,self.hook)):
            for change in ({'path':'/changed/python','version':'3.13.16'},{'path':current['components']['interpreter']['path'],'version':'3.14.0'}):
                with self.subTest(role=role,change=change):
                    self.assertFalse(matches(self.pair,changed(current,'interpreter',change),role,peer))

    def test_checksum_size_and_contract_guards_are_not_bypassed(self):
        for value in (None,{},dict(self.hook,sha256='0'*64),changed(self.hook,'contract_version',True),
                      changed(self.hook,'extra','x'*40000)):
            self.assertIsNone(shared(value))
        for key in self.pair:
            value=copy.deepcopy(self.pair);value[key]='changed'
            self.assertFalse(matches(value,self.mcp,'mcp',self.hook))

    def row(self,**extra):
        return dict(rowid=1,fingerprint_sha256=self.hook['sha256'],capability='toolgap',state='verified_in_use',
            evidence_key='fixture-receipt',observed_ms=1,proof_json=json.dumps({'runtime_pair':self.pair}),**extra)

    def test_readonly_projection_requires_the_actual_current_hook_peer(self):
        row=self.row(); original=copy.deepcopy(row)
        result,linked=align_health([row],self.mcp,{self.hook['sha256']:self.hook})
        self.assertEqual(result[0]['fingerprint_sha256'],self.mcp['sha256'])
        self.assertEqual(linked,[self.hook['sha256']]);self.assertEqual(row,original)
        stale,_=align_health([row],self.mcp,{})
        self.assertEqual(evidence_states(stale,self.mcp['sha256'])['toolgap']['state'],'reverify_required')

    def test_malformed_proof_does_not_keep_a_current_pass(self):
        row=self.row();row['fingerprint_sha256']=self.mcp['sha256']
        for raw in ('{broken','[]','x'*17000):
            row['proof_json']=raw
            result,_=align_health([row],self.mcp,{self.mcp['sha256']:self.mcp})
            self.assertEqual(result[0]['state'],'reverify_required')

    def test_later_failure_wins_over_the_paired_pass(self):
        fail=self.row();fail.update(rowid=2,state='unavailable',observed_ms=2,proof_json='{}')
        result,_=align_health([self.row(),fail],self.mcp,{self.hook['sha256']:self.hook})
        self.assertEqual(evidence_states(result,self.mcp['sha256'])['toolgap']['state'],'unavailable')


class RuntimePairStoreTests(M1Fixture):
    def setup_roles(self):
        helper=capability_cases.CapabilityTests();self.addCleanup(helper.doCleanups)
        f,b=helper.setup_passive();self.helper=helper
        self.mcp=copy.deepcopy(helper.observation)
        self.mcp['fingerprint']=changed(self.mcp['fingerprint'],'interpreter',{'path':'/fixture/mcp/python','version':'3.13.16'})
        return f,b

    def save_mcp(self,f,b,created=None):
        f.core.native_request_identity={'thread_id':'m1-fixture-chat','turn_id':'synthetic-runtime-pair-turn'}
        request=b.checkpoint(f,created) if created else f.m1_helper.checkpoint_request(f)
        with mock.patch('memory_v65_fingerprint.current',side_effect=lambda *a,**k:copy.deepcopy(self.mcp)):
            out=f.core.execute('checkpoint_task',request)
        self.assertTrue(out['ok'],out);return out

    def health(self,f):
        before=self.sqlstate(f)
        with mock.patch('memory_v65_fingerprint.current',side_effect=lambda *a,**k:copy.deepcopy(self.mcp)):
            out=self.api(f,'health_status',budget={'max_bytes':65536})
        self.assertTrue(out['ok'],out);self.assertEqual(before,self.sqlstate(f));return out['data']

    def calibrate(self,f,b):
        for _ in range(5):self.helper.post(f,b)
        saved=self.save_mcp(f,b)
        _,data=self.helper.post(f,b,tool='memory_checkpoint_task')
        self.assertIn('toolgap',data['capabilities_observed_in_use']);return saved,data

    def test_mixed_native_receipt_calibrates_hook_and_readonly_server_health(self):
        f,b=self.setup_roles();saved,data=self.calibrate(f,b)
        pair=saved['data']['checkpoint_transport_observation']['runtime_pair']
        self.assertTrue(matches(pair,self.mcp['fingerprint'],'mcp',self.helper.observation['fingerprint']))
        status=self.health(f)
        self.assertEqual(status['capabilities']['toolgap']['state'],'verified_in_use')
        self.assertIn(self.helper.observation['fingerprint']['sha256'],status['linked_hook_fingerprints'])
        server=ServerHealth();report=server.report(('fixture','chat'),{'available':True,**status},True)
        self.assertNotEqual(report['reason'],'integration_fingerprint_changed')
        self.assertFalse(status['native_host_qualified'])

    def test_new_mcp_interpreter_needs_a_new_actual_save_and_readback(self):
        f,b=self.setup_roles();self.calibrate(f,b)
        self.mcp['fingerprint']=changed(self.mcp['fingerprint'],'interpreter',{'path':'/fixture/mcp/new-python','version':'3.14.0'})
        self.assertEqual(self.health(f)['capabilities']['toolgap']['state'],'reverify_required')
        self.save_mcp(f,b);self.helper.post(f,b,tool='memory_checkpoint_task')
        self.assertEqual(self.health(f)['capabilities']['toolgap']['state'],'verified_in_use')

    def test_mixed_request_echo_enables_only_the_verified_fallback(self):
        f,b=self.setup_roles();self.calibrate(f,b)
        later=f.core.now()+60001;f.core.clock=lambda:later;b.sample(f,10020)
        for _ in range(5):_,data=self.helper.post(f,b)
        self.assertTrue(data['checkpoint_due'],data)
        self.save_mcp(f,b,created=data['request_created'])
        _,data=self.helper.post(f,b,tool='memory_checkpoint_task')
        self.assertIn('model_visible_delivery',data['capabilities_observed_in_use'])
        status=self.health(f);server=ServerHealth()
        report=server.report(('fixture','chat'),{'available':True,**status},True)
        self.assertEqual(report['automatic_checkpointing'],'degraded')
        self.assertEqual(report['fallback_mode'],'verified_toolgap_with_provisional_or_missing_meter')
        self.assertFalse(status['native_host_qualified'])

    def test_save_before_command_runtime_observation_cannot_calibrate_later(self):
        helper=capability_cases.CapabilityTests();self.addCleanup(helper.doCleanups);self.helper=helper
        with mock.patch.object(helper,'post',return_value=(None,{})):
            f,b=helper.setup_passive()
        self.mcp=copy.deepcopy(helper.observation)
        self.mcp['fingerprint']=changed(self.mcp['fingerprint'],'interpreter',{'path':'/fixture/mcp/python','version':'3.13.16'})
        saved=self.save_mcp(f,b)
        self.assertIsNone(saved['data']['checkpoint_transport_observation']['runtime_pair'])
        for _ in range(6):_,data=helper.post(f,b)
        self.assertFalse(data['capability_evidence']['toolgap_verified'])
        self.assertEqual(helper.rows(f),[])
        self.save_mcp(f,b);_,data=helper.post(f,b,tool='memory_checkpoint_task')
        self.assertIn('toolgap',data['capabilities_observed_in_use'])

    def test_new_hook_interpreter_cannot_recalibrate_from_the_old_receipt(self):
        f,b=self.setup_roles();self.calibrate(f,b);old_rows=self.helper.rows(f)
        self.helper.observation['fingerprint']=changed(self.helper.observation['fingerprint'],'interpreter',{'path':'/fixture/hook/new-python','version':'3.10.0'})
        for _ in range(6):_,data=self.helper.post(f,b)
        self.assertFalse(data['capability_evidence']['toolgap_verified'])
        self.assertEqual(old_rows,self.helper.rows(f))
        self.assertEqual(self.health(f)['capabilities']['toolgap']['state'],'reverify_required')
        self.save_mcp(f,b);self.helper.post(f,b,tool='memory_checkpoint_task')
        self.assertEqual(self.health(f)['capabilities']['toolgap']['state'],'verified_in_use')

    def test_different_shared_host_version_cannot_link_the_roles(self):
        f,b=self.setup_roles()
        active=copy.deepcopy(self.mcp['fingerprint']['components']['active_versions']);active['app_version']='different-host-version'
        self.mcp['fingerprint']=changed(self.mcp['fingerprint'],'active_versions',active)
        for _ in range(5):self.helper.post(f,b)
        saved=self.save_mcp(f,b)
        self.assertIsNone(saved['data']['checkpoint_transport_observation']['runtime_pair'])
        _,data=self.helper.post(f,b,tool='memory_checkpoint_task')
        self.assertEqual(data['capabilities_observed_in_use'],[])

    def test_portable_observation_cannot_replace_the_saved_command_runtime(self):
        f,b=self.setup_roles();original=copy.deepcopy(self.helper.observation['fingerprint'])
        self.helper.observation['fingerprint']=changed(original,'interpreter',{'path':'/untrusted/portable','version':'9.0'})
        self.helper.post(f,b,command=False)
        state=json.loads(self.query(f,'SELECT state_json FROM pm65_watch',plane='continuity')[0]['state_json'])
        self.assertEqual(state['command_fingerprint'],original)

    def test_mixed_meter_failure_is_not_hidden_by_the_other_interpreter(self):
        f,b=self.setup_roles();self.calibrate(f,b)
        f.transcript.write_text('not valid json\n')
        self.helper.post(f,b)
        status=self.health(f)
        self.assertEqual(status['capabilities']['meter']['state'],'unavailable')
        self.assertTrue(any(m['available'] is False for m in status['meter_observations']))

    def test_current_meter_failure_survives_mcp_interpreter_change_without_a_pass(self):
        f,b=self.setup_roles();self.calibrate(f,b)
        f.transcript.write_text('not valid json\n');self.helper.post(f,b)
        before=self.health(f)
        self.mcp['fingerprint']=changed(self.mcp['fingerprint'],'interpreter',
            {'path':'/fixture/mcp/restarted-python','version':'3.14.0'})
        after=self.health(f)
        self.assertEqual(after['capabilities']['meter'],before['capabilities']['meter'])
        self.assertEqual(after['capabilities']['meter']['state'],'unavailable')
        self.assertEqual(after['meter_observations'],before['meter_observations'])
        self.assertEqual(after['linked_hook_fingerprints'],[])
        self.assertEqual(after['capabilities']['toolgap']['state'],'reverify_required')

    def test_old_meter_failure_is_not_current_after_shared_dependencies_change(self):
        f,b=self.setup_roles();self.calibrate(f,b)
        f.transcript.write_text('not valid json\n');self.helper.post(f,b)
        current=copy.deepcopy(self.mcp['fingerprint'])
        for field in current['components']:
            if field=='interpreter':continue
            with self.subTest(dependency=field):
                self.mcp['fingerprint']=changed(current,field,'changed')
                after=self.health(f)
                self.assertEqual(after['meter_observations'],[])
                self.assertNotEqual(after['capabilities']['meter']['state'],'unavailable')

    def test_positive_meter_observation_needs_the_new_mcp_runtime_pair(self):
        f,b=self.setup_roles();self.calibrate(f,b)
        before=self.health(f)
        self.assertTrue(any(m['available'] is True for m in before['meter_observations']))
        self.mcp['fingerprint']=changed(self.mcp['fingerprint'],'interpreter',
            {'path':'/fixture/mcp/restarted-python','version':'3.14.0'})
        after=self.health(f)
        self.assertEqual(after['meter_observations'],[])
        self.assertEqual(after['linked_hook_fingerprints'],[])
        self.assertNotIn(after['capabilities']['meter']['state'],('qualified','verified_in_use'))


if __name__=='__main__':unittest.main()
