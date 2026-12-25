# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""S3 health/capacity components; these fixtures do not qualify native hosts."""
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'codex-skills-folder/project-memory/scripts'))
from memory_v65_health import HookActivityMonitor
from memory_v65_capacity import resolve_codex_capacity


class HealthTests(unittest.TestCase):
    def setUp(self):
        # These cases inspect immediately; the 6.5.6 settle window has its own tests.
        self.monitor=HookActivityMonitor(settle_seconds=0)
        self.options={'identity_exact':True,'hooks_present':True}

    def call(self,key='one',marker='old'):
        self.monitor.begin(key,marker)
        self.monitor.finish(key,marker)

    def status(self,key='one',marker='old',**changes):
        return self.monitor.inspect(key,marker,**dict(self.options,**changes))

    def test_U4_two_served_calls_without_hook_activity_are_visible(self):
        self.call()
        self.assertNotEqual(self.status()['state'],'unavailable')
        self.call()
        result=self.status()
        self.assertEqual(result['reason'],'hooks_not_observed')
        self.assertIn('re-approve',result['trust_action'])
        self.assertIn('recall',result['preserved_capabilities'])

    def test_concurrent_calls_do_not_imply_missing_hooks_while_inflight(self):
        self.monitor.begin('one','old')
        self.monitor.begin('one','old')
        self.monitor.finish('one','old')
        self.assertEqual(self.status()['reason'],'calls_in_flight')
        self.monitor.finish('one','new-hook')
        self.assertNotEqual(self.status(marker='new-hook')['state'],'unavailable')

    def test_new_hook_observation_resets_silence_counter(self):
        self.call();self.call()
        self.assertEqual(self.status()['completed_calls_since_hook'],2)
        self.assertEqual(self.status(marker='new')['completed_calls_since_hook'],0)

    def test_U5_missing_hook_configuration_is_a_specific_failure(self):
        result=self.status(hooks_present=False)
        self.assertEqual(result['reason'],'required_hook_entries_missing')
        self.assertFalse(result['native_host_qualified'])

    def test_unknown_identity_uses_unconfirmed_label(self):
        self.call();self.call()
        self.assertEqual(self.status(identity_exact=False)['reason'],'hooks_not_observed_unconfirmed')

    def test_U12_no_calls_is_idle_even_with_historical_hook_marker(self):
        result=self.status(last_hook_ms=1)
        self.assertEqual(result['reason'],'idle_not_checked')
        self.assertEqual(result['last_hook_ms'],1)

    def test_U13_reconnect_starts_unknown_and_keeps_supplied_history(self):
        self.call();self.call()
        restarted=HookActivityMonitor()
        result=restarted.inspect('one','old',last_hook_ms=123,**self.options)
        self.assertEqual(result['reason'],'idle_not_checked')
        self.assertEqual(result['last_hook_ms'],123)
        self.assertEqual(result['completed_calls_since_hook'],0)

    def test_new_fingerprint_requires_reverification_without_claiming_broken(self):
        result=self.status(previous_fingerprint='old',current_fingerprint='new')
        self.assertEqual(result['state'],'reverify_required')
        self.assertTrue(result['fingerprint_changed'])

    def test_chat_counters_are_isolated(self):
        self.call();self.call()
        self.assertEqual(self.status(key='two')['reason'],'idle_not_checked')
        self.assertEqual(self.status()['reason'],'hooks_not_observed')

    def test_monitor_is_bounded_and_does_not_evict_inflight(self):
        m=HookActivityMonitor(maximum_sessions=1)
        self.assertTrue(m.begin('one',None))
        self.assertFalse(m.begin('two',None))
        self.assertEqual(m.inspect('two',None,**self.options)['reason'],'monitor_capacity_exhausted')
        m.finish('one',None)
        self.assertTrue(m.begin('two',None))


class ConfigCapacityTests(unittest.TestCase):
    def observation(self,limit,scope='total'):
        return {'available':True,'limits':{'model_auto_compact_token_limit':limit,
                                         'model_auto_compact_token_limit_scope':scope}}

    def test_all_observed_limits_only_reduce_window(self):
        c=resolve_codex_capacity(475000,[self.observation(450000),self.observation(500000)])
        self.assertEqual(c['effective_capacity_tokens'],450000)
        self.assertEqual(c['interval_tokens'],90000)

    def test_unknown_prefix_is_not_guessed(self):
        c=resolve_codex_capacity(475000,[self.observation(100000,'body_after_prefix')])
        self.assertEqual(c['effective_capacity_tokens'],475000)
        self.assertIn('config_0:body_prefix_unknown',c['unavailable_inputs'])

    def test_known_prefix_and_explicit_override_are_source_labelled(self):
        c=resolve_codex_capacity(475000,[self.observation(100000,'body_after_prefix')],
                                 prefix_tokens=30000,user_cap=120000)
        self.assertEqual(c['effective_capacity_tokens'],120000)
        self.assertEqual(c['interval_tokens'],24000)
        self.assertTrue(any(x['source']=='explicit_checkpoint_capacity_cap' for x in c['inputs']))

    def test_missing_config_and_bool_limit_never_invent_numbers(self):
        c=resolve_codex_capacity(256000,[{'available':False},self.observation(True)])
        self.assertEqual(c['effective_capacity_tokens'],256000)
        self.assertEqual(len(c['unavailable_inputs']),2)


if __name__=='__main__':unittest.main()

