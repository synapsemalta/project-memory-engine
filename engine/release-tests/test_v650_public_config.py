# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Configured limits, persistent charges and host policy on disposable fixtures."""
import contextlib
import dataclasses
import importlib.util
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
import uuid
from test_v620_m1 import M1Fixture, SCRIPTS
import test_v650_recovery_package as package_cases
import test_v650_recovery_card as card_cases
import test_v650_recovery_store as store_cases
import test_v650_context_sizing as sizing_cases
import test_v650_health_api as health_cases
import test_v650_scheduler as scheduler_cases
import test_v650_episode_store as episode_cases
import test_v650_response_accounting as response_cases
from memory_v65_config import DEFAULTS, SPECS, parse, snapshot, InvalidConfiguration, floor_fraction
from memory_v65_recovery_budget import allowance, no_meter_core_allowance, charge, payload_limit, RecoveryBudgetExceeded
from memory_v65_recovery_store import reserve, account, update_allowance, request_core_fallback, inspect
from memory_v65_health import HookActivityMonitor


class PublicConfigTests(unittest.TestCase):
    def test_normalized_controls_and_invalid_values_are_bounded_and_content_free(self):
        supplied={'checkpoint_interval_divisor':'7','recovery_reserve_fraction':'0.6',
            'recovery_per_call_overhead_bytes':'1200','automatic_binding_enabled':'false',
            'health_hook_silence_calls':'4','post_recovery_optional_fraction':'0.01'}
        values,bad=parse(supplied,strict=True)
        self.assertEqual(bad,[]);self.assertEqual(values['checkpoint_interval_divisor'],7)
        self.assertEqual(values['recovery_reserve_fraction'],0.6)
        self.assertEqual(values['recovery_per_call_overhead_bytes'],1200)
        self.assertFalse(values['automatic_binding_enabled'])
        invalid={'checkpoint_interval_divisor':True,'recovery_reserve_fraction':'NaN',
            'recovery_allowance_max_bytes':'secret-invalid-configuration-value',
            'recovery_per_call_overhead_bytes':599,'stop_continuation_enabled':'invalid'}
        with self.assertRaises(InvalidConfiguration) as raised:parse(invalid,strict=True)
        self.assertNotIn('secret-invalid',str(raised.exception))
        values,bad=parse(invalid);self.assertEqual(set(bad),set(invalid))
        self.assertFalse(values['stop_continuation_enabled'])
        for bad_value in ('Infinity','-Infinity',float('nan'),True,[],{},'1e-9999999'):
            with self.subTest(value=repr(bad_value)):
                with self.assertRaises(InvalidConfiguration):parse({'recovery_capacity_fraction':bad_value},strict=True)

    def test_both_platform_readers_expose_controls_without_rewriting_existing_configuration(self):
        root=SCRIPTS.parents[4]
        package=SCRIPTS.parents[2]
        for platform,pkg in (('mac','MAC_Project_Memory_6.2.1'),('windows','WINDOWS_Project_Memory_6.2.1')):
            if (package/'S8-CANDIDATE.json').is_file():
                # A sealed single-platform package is not laid out like the
                # development repository. Its two parser fixtures are captured
                # and hashed by the packager, not read from a moving checkout.
                path=package/'release-tests/platform-readers'/platform/'memory_db.py'
            else:path=root/platform/pkg/'codex-skills-folder/project-memory/scripts/memory_db.py'
            with self.subTest(platform=platform),tempfile.TemporaryDirectory(prefix='pm650-controls-') as tmp:
                spec=importlib.util.spec_from_file_location('config_fixture_'+platform,path)
                helper=importlib.util.module_from_spec(spec);spec.loader.exec_module(helper)
                text='continuity:\n'+''.join('  '+k+': '+helper._yaml_value(v)+'\n'
                    for k,v in helper.CONTINUITY_DEFAULTS.items() if k not in helper.CONTINUITY_OPTIONAL_DEFAULTS)
                file=Path(tmp)/'config.yaml';file.write_text(text);before=file.read_bytes()
                self.assertFalse(helper.ensure_continuity_config(tmp));self.assertEqual(file.read_bytes(),before)
                observed=helper.continuity_config(tmp)
                for key,expected in DEFAULTS.items():self.assertEqual(observed[key],expected,key)
                self.assertEqual(observed['_invalid_controls'],[])
                file.write_text(text+'  recovery_reserve_fraction: 0.6\n  health_hook_silence_calls: 4\n')
                before=file.read_bytes();observed=helper.continuity_config(tmp)
                self.assertEqual(observed['recovery_reserve_fraction'],0.6)
                self.assertEqual(observed['health_hook_silence_calls'],4);self.assertEqual(file.read_bytes(),before)

    def test_recovery_policy_keeps_old_defaults_and_exact_fraction_rounding(self):
        original=allowance(256000,150000,occupancy_fresh=True,meter_available=True)
        self.assertEqual(original.max_bytes,3600);self.assertIsNone(original.policy)
        legacy=dataclasses.asdict(original);legacy.pop('policy')
        self.assertEqual(type(original)(**legacy),original)
        configured=allowance(256000,150000,occupancy_fresh=True,meter_available=True,
            policy={'recovery_reserve_fraction':0.6,'recovery_allowance_max_bytes':2048})
        self.assertEqual(configured.reserve_tokens,153600);self.assertEqual(configured.max_bytes,0)
        self.assertEqual(floor_fraction(475000,0.06),28500)
        self.assertIsNone(snapshot({k:v for k,v in DEFAULTS.items() if k.startswith('recovery_')}))

    def test_unknown_capacity_and_core_fallback_follow_configured_shared_ceiling(self):
        unknown=allowance(policy={'recovery_unknown_capacity_tokens':50000,
            'recovery_unknown_fraction':0.01,'recovery_unknown_max_bytes':2048,
            'recovery_unknown_core_ceiling_bytes':1024,'recovery_allowance_max_bytes':768})
        self.assertEqual(unknown.max_bytes,500)
        self.assertEqual(no_meter_core_allowance(unknown).max_bytes,768)
        self.assertEqual(no_meter_core_allowance(unknown).policy,unknown.policy)

    def test_configured_card_limit_counts_utf8_and_keeps_host_ceiling(self):
        a=allowance(475000,10000,occupancy_fresh=True,meter_available=True,
            policy={'recovery_card_max_bytes':1000,'recovery_per_call_overhead_bytes':1200})
        self.assertEqual(payload_limit(a,kind='card'),1000)
        self.assertEqual(charge(a,0,'日本語',kind='tool'),1209)
        with self.assertRaises(RecoveryBudgetExceeded):charge(a,0,'日'*334,kind='card')
        bigger=allowance(475000,10000,occupancy_fresh=True,meter_available=True,
            policy={'recovery_card_max_bytes':9000})
        # 7.8.0: the hosts print an accounted card up to 9,000 bytes, so the setting's top is the card's ceiling.
        self.assertEqual(payload_limit(bigger,kind='card'),9000)

    def test_health_threshold_is_per_session_report_and_does_not_change_other_sessions(self):
        monitor=HookActivityMonitor(settle_seconds=0);options={'identity_exact':True,'hooks_present':True}
        for key in ('one','two'):
            for _ in range(2):monitor.begin(key,'marker');monitor.finish(key,'marker')
        self.assertNotEqual(monitor.inspect('one','marker',threshold=4,**options)['state'],'unavailable')
        self.assertEqual(monitor.inspect('two','marker',threshold=2,**options)['reason'],'hooks_not_observed')
        for _ in range(2):monitor.begin('one','marker');monitor.finish('one','marker')
        self.assertEqual(monitor.inspect('one','marker',threshold=4,**options)['reason'],'hooks_not_observed')

    def test_large_output_fraction_changes_only_its_threshold(self):
        for fraction,expected in ((0.25,'large_output'),(0.4,None)):
            h=scheduler_cases.SchedulerTests();h.setUp();h.settings['large_output_fraction']=fraction
            h.step(10000);out=h.step(37000,size=14000)
            self.assertEqual(out['trigger_reason'],expected)


class ConfiguredRecoveryTests(M1Fixture):
    def configure(self,f,**values):
        with (f.memory/'config.yaml').open('a') as stream:
            for key,value in values.items():stream.write('  '+key+': '+str(value)+'\n')

    def package_fixture(self,**kw):
        h=package_cases.RecoveryPackageTests();self.addCleanup(h.doCleanups)
        return h,h.fresh(**kw)

    def store_fixture(self,current=None):
        h=store_cases.RecoveryStoreTests();self.addCleanup(h.doCleanups)
        return h,h.fresh(current)

    def test_original_QA_zero_headroom_returns_only_fully_accounted_diagnostic(self):
        h,f=self.package_fixture(post_used=150000)
        self.configure(f,recovery_reserve_fraction=0.6,recovery_allowance_max_bytes=2048,
            recovery_per_call_overhead_bytes=1200)
        before=self.sqlstate(f)['durable'];out=h.package(f)
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'RECOVERY_BUDGET_EXCEEDED')
        self.assertNotIn('package',out['data']);self.assertFalse(out['data']['mutation_ready'])
        self.assertFalse(out['data']['memory_content_returned'])
        accounting=out['data']['recovery_accounting']
        self.assertEqual(accounting['state'],'outside_allowance_control_diagnostic')
        self.assertEqual(accounting['framing_bytes'],1200)
        ledger=h.ledger(f);a=json.loads(ledger['allowance_json'])
        self.assertEqual(a['max_bytes'],0);self.assertEqual(a['reserve_tokens'],153600)
        self.assertEqual(ledger['charged_bytes'],len(f.module.canonical(out).encode())+1200)
        self.assertEqual(before,self.sqlstate(f)['durable'])

    def test_custom_framing_is_exact_for_content_repeat_and_remaining_allowance(self):
        h,f=self.package_fixture();self.configure(f,recovery_per_call_overhead_bytes=1200,
            recovery_allowance_max_bytes=12000)
        out=h.package(f);self.assertTrue(out['ok'],out)
        repeated=h.package(f);self.assertTrue(repeated['ok'],repeated)
        ledger=h.ledger(f)
        self.assertEqual(ledger['charged_bytes'],sum(len(f.module.canonical(x).encode())+1200 for x in (out,repeated)))
        self.assertEqual(ledger['reserved_bytes'],0)
        self.assertEqual(self.query(f,'SELECT framing_bytes FROM pm65_recovery_framing',plane='continuity'),
            [{'framing_bytes':1200},{'framing_bytes':1200}])

    def test_reservation_uses_its_original_framing_after_policy_change(self):
        initial=allowance(475000,10000,occupancy_fresh=True,meter_available=True,
            policy={'recovery_per_call_overhead_bytes':1200})
        h,f=self.store_fixture(initial);did=str(uuid.uuid4())
        with h.tx(f) as conn:reserve(conn,*h.args(f),did,'prepare_context',kind='tool',payload_bytes=1000,now_ms=104)
        self.assertEqual(h.state(f)['reserved_bytes'],2200)
        changed=allowance(475000,10000,occupancy_fresh=True,meter_available=True,
            policy={'recovery_per_call_overhead_bytes':2400})
        with h.tx(f) as conn:
            state=inspect(conn,*h.args(f));update_allowance(conn,*h.args(f),changed,
                expected_revision=state['allowance_revision'],now_ms=105)
            account(conn,*h.args(f),did,'x'*100,now_ms=106)
        self.assertEqual(h.state(f)['charged_bytes'],1300);self.assertEqual(h.state(f)['reserved_bytes'],0)
        h.send(f,'x'*100);self.assertEqual(h.state(f)['charged_bytes'],3800)

    def test_smaller_policy_keeps_prior_reservations_and_refuses_overdraw(self):
        h,f=self.store_fixture();did=str(uuid.uuid4())
        with h.tx(f) as conn:reserve(conn,*h.args(f),did,'prepare_context',kind='tool',payload_bytes=5000,now_ms=104)
        small=allowance(475000,10000,occupancy_fresh=True,meter_available=True,
            policy={'recovery_allowance_max_bytes':512})
        with h.tx(f) as conn:
            update_allowance(conn,*h.args(f),small,expected_revision=0,now_ms=105)
        state=h.state(f);self.assertEqual(state['reserved_bytes'],5600);self.assertEqual(state['remaining_bytes'],0)
        before=self.sqlstate(f)
        with self.assertRaises(RecoveryBudgetExceeded):
            with h.tx(f) as conn:account(conn,*h.args(f),did,'small response',now_ms=106)
        self.assertEqual(before,self.sqlstate(f))

    def test_no_meter_fallback_policy_can_tighten_but_cannot_refill(self):
        h,f=self.store_fixture(allowance())
        with h.tx(f) as conn:request_core_fallback(conn,*h.args(f),now_ms=104)
        self.assertEqual(h.state(f)['allowance']['max_bytes'],8192)
        smaller=allowance(policy={'recovery_unknown_core_ceiling_bytes':2048})
        with h.tx(f) as conn:
            state=inspect(conn,*h.args(f));update_allowance(conn,*h.args(f),smaller,
                expected_revision=state['allowance_revision'],now_ms=105)
        self.assertEqual(h.state(f)['allowance']['max_bytes'],2048)
        with h.tx(f) as conn:
            state=inspect(conn,*h.args(f));update_allowance(conn,*h.args(f),allowance(),
                expected_revision=state['allowance_revision'],now_ms=106)
        self.assertEqual(h.state(f)['allowance']['max_bytes'],2048)
        with self.assertRaisesRegex(ValueError,'already requested'):
            with h.tx(f) as conn:request_core_fallback(conn,*h.args(f),now_ms=107)

    def test_legacy_ledger_and_delivery_rows_read_without_creating_framing_table(self):
        h,f=self.store_fixture();h.send(f,'original response')
        with h.tx(f) as conn:
            row=conn.execute('SELECT allowance_json FROM pm65_recovery_ledger').fetchone()
            old=json.loads(row[0]);old.pop('policy',None)
            conn.execute('UPDATE pm65_recovery_ledger SET allowance_json=?',(json.dumps(old),))
            conn.execute('DROP TABLE pm65_recovery_framing')
        before=self.sqlstate(f)
        with contextlib.closing(sqlite3.connect(f.memory/'runtime/continuity.sqlite')) as conn:
            recovered=inspect(conn,*h.args(f))
        self.assertEqual(recovered['charged_bytes'],len('original response')+600)
        self.assertEqual(before,self.sqlstate(f))
        original=self.query(f,'SELECT * FROM pm65_recovery_deliveries',plane='continuity')
        with h.tx(f):pass
        self.assertEqual(original,self.query(f,'SELECT * FROM pm65_recovery_deliveries',plane='continuity'))

    def test_fallback_ceiling_survives_stale_transitions_until_fresh_occupancy(self):
        h,f=self.store_fixture(allowance())
        with h.tx(f) as conn:request_core_fallback(conn,*h.args(f),now_ms=104)
        h.send(f,'original fallback content');spent=h.state(f)['charged_bytes']
        for now,incoming,expected in (
            (106,allowance(1000000,meter_available=True),8192),
            (107,allowance(1000000,meter_available=True),8192),
            (108,allowance(policy={'recovery_unknown_core_ceiling_bytes':2048}),2048),
            (109,allowance(1000000,meter_available=True),2048),
            (110,allowance(1000000,100000,occupancy_fresh=True,meter_available=True),49152),
            (111,allowance(1000000,meter_available=True),12288),
        ):
            with self.subTest(now=now):
                with h.tx(f) as conn:
                    current=inspect(conn,*h.args(f));update_allowance(conn,*h.args(f),incoming,
                        expected_revision=current['allowance_revision'],now_ms=now)
                state=h.state(f);self.assertEqual(state['allowance']['max_bytes'],expected)
                self.assertEqual(state['charged_bytes'],spent)
                self.assertEqual(state['remaining_bytes'],expected-spent)
        with self.assertRaisesRegex(ValueError,'already requested'):
            with h.tx(f) as conn:request_core_fallback(conn,*h.args(f),now_ms=112)

    def test_public_package_cannot_refill_fallback_from_a_stale_meter(self):
        h,f=self.package_fixture(no_meter=True)
        first=h.package(f,no_meter_core_once=True);self.assertTrue(first['ok'],first)
        self.assertEqual(first['data']['recovery_budget']['max_bytes'],8192)
        ep=episode_cases.EpisodeStoreTests();self.addCleanup(ep.doCleanups)
        with ep.tx(f) as conn:
            key,raw=conn.execute('SELECT watch_key,state_json FROM pm65_watch').fetchone()
            state=json.loads(raw);state['effective_capacity_tokens']=1000000
            state['context_capacity_tokens']=1000000   # 6.7.1: recovery reads the chat's real room first
            state['recovery_meter']={'episode_id':f.episode,'available':True,'fresh':False,'after_episode':False,
                'sample':{'window_tokens':1000000,'used_tokens':100000,'timestamp_ms':f.core.now()-600001}}
            conn.execute('UPDATE pm65_watch SET state_json=? WHERE watch_key=?',(json.dumps(state),key))
        # The lifecycle fixture already delivered a charged hook card before
        # this package. Preserve it along with every later response charge.
        before=self.sqlstate(f)['durable'];total=h.ledger(f)['charged_bytes']
        for _ in range(2):
            out=h.package(f);self.assertFalse(out['ok'],out)
            self.assertEqual(out['error']['code'],'RECOVERY_BUDGET_EXCEEDED')
            self.assertNotIn('package',out['data']);self.assertFalse(out['data']['mutation_ready'])
            total+=len(f.module.canonical(out).encode())+600
            ledger=h.ledger(f);self.assertEqual(json.loads(ledger['allowance_json'])['max_bytes'],8192)
            self.assertEqual(ledger['charged_bytes'],total)
        self.assertEqual(before,self.sqlstate(f)['durable'])

    def test_first_scoped_metadata_accounts_custom_framing_on_prior_table_layout(self):
        for options in ({},{'budget':{'max_bytes':2048}}):
            with self.subTest(options=options):
                h=response_cases.ResponseAccountingTests();self.addCleanup(h.doCleanups)
                ep=episode_cases.EpisodeStoreTests();self.addCleanup(ep.doCleanups)
                f=h.fresh();f.guard.larger_window_fixture(f)
                self.assertTrue(f.package_helper.package(f)['ok'])
                with ep.tx(f) as conn:
                    old=json.loads(conn.execute('SELECT allowance_json FROM pm65_recovery_ledger').fetchone()[0])
                    old.pop('policy',None)
                    conn.execute('UPDATE pm65_recovery_ledger SET allowance_json=?',(json.dumps(old),))
                    conn.execute('DROP TABLE pm65_recovery_framing')
                self.configure(f,recovery_per_call_overhead_bytes=1200)
                before=self.sqlstate(f);spent=h.ledger(f)['charged_bytes']
                old_rows=self.query(f,'SELECT * FROM pm65_recovery_deliveries',plane='continuity')
                refused=h.metadata(f,'status',host_session_key='codex:foreign')
                self.assertFalse(refused['ok'],refused);self.assertEqual(before,self.sqlstate(f))
                out=h.metadata(f,'status',**options)
                if options:
                    self.assertFalse(out['ok'],out)
                    self.assertEqual(out['data']['recovery_accounting']['state'],'charged_to_recovery')
                    self.assertEqual(out['data']['recovery_accounting']['framing_bytes'],1200)
                else:
                    self.assertTrue(out['ok'],out)
                    self.assertEqual(out['data']['recovery_budget']['framing_bytes'],1200)
                self.assertEqual(h.ledger(f)['charged_bytes'],spent+len(f.module.canonical(out).encode())+1200)
                self.assertEqual(before['durable'],self.sqlstate(f)['durable'])
                self.assertEqual(self.query(f,'SELECT framing_bytes FROM pm65_recovery_framing',plane='continuity'),
                    [{'framing_bytes':1200}])
                new_rows=self.query(f,'SELECT * FROM pm65_recovery_deliveries',plane='continuity')
                self.assertTrue(all(row in new_rows for row in old_rows))

    def test_post_recovery_optional_fraction_is_used_without_cutting_required_content(self):
        h=sizing_cases.ContextSizingTests();self.addCleanup(h.doCleanups);f=h.seeded(1000000)
        self.configure(f,post_recovery_optional_fraction=0.01)
        out=h.prepare(f);self.assertTrue(out['ok'],out)
        self.assertEqual(out['data']['optional_context_sizing']['optional_target_bytes'],10000)
        self.assertTrue(out['data']['required_complete']);self.assertTrue(out['data']['mutation_ready'])
        self.assertTrue(out['data']['required'])

    def test_configured_card_ceiling_refuses_an_overlong_mandatory_action(self):
        h=card_cases.RecoveryCardTests();self.addCleanup(h.doCleanups)
        f=h.fresh(next_action='Mandatory continuation detail. '*32)
        self.configure(f,recovery_card_max_bytes=512)
        before=self.sqlstate(f)['durable'];out=h.card(f)
        self.assertIsNone(out['message'])
        self.assertEqual(h.ledger(f)['charged_bytes'],0)
        self.assertEqual(before,self.sqlstate(f)['durable'])

    def test_configured_health_delivery_and_silence_thresholds_are_readonly(self):
        h=health_cases.HealthAPITests();self.addCleanup(h.doCleanups);f,b=h.setup_watch()
        self.configure(f,health_delivery_failures=1,health_hook_silence_calls=4)
        before=self.sqlstate(f);out=h.status(f);self.assertTrue(out['ok'],out)
        self.assertEqual(out['data']['health_thresholds']['health_hook_silence_calls'],4)
        self.assertIn('delivery_or_compliance_failure',[x['reason'] for x in out['data']['observed_failures']])
        self.assertEqual(before,self.sqlstate(f))

    def test_invalid_recovery_policy_never_returns_memory_or_registers_context(self):
        h,f=self.package_fixture();self.configure(f,recovery_reserve_fraction='NaN')
        before=self.sqlstate(f)['durable'];out=h.package(f)
        self.assertFalse(out['ok'],out);self.assertNotIn('package',out['data'])
        self.assertFalse(out['data']['mutation_ready']);self.assertEqual(before,self.sqlstate(f)['durable'])

    def test_server_reports_each_projects_configured_silence_threshold(self):
        from memory_v65_mcp_health import ServerHealth
        h=health_cases.HealthAPITests();self.addCleanup(h.doCleanups)
        f,_=h.setup_watch();g,_=h.setup_watch();self.configure(f,health_hook_silence_calls=4)
        server=ServerHealth(settle_seconds=0);native={'thread_id':'m1-fixture-chat','turn_id':'synthetic-config-fixture'}
        states=[]
        for fixture in (f,g):
            invoke=lambda root,op,req:fixture.core.execute(op,req)
            for _ in range(2):
                ticket=server.begin(invoke,str(fixture.root),fixture.identity2,native)
                report=server.finish(invoke,str(fixture.root),fixture.identity2,native,ticket)
            states.append(report)
        self.assertEqual(states[0]['hook_silence_threshold'],4)
        self.assertNotEqual(states[0]['state'],'unavailable')
        self.assertEqual(states[1]['hook_silence_threshold'],2)
        self.assertEqual(states[1]['reason'],'hooks_not_observed')


if __name__=='__main__':unittest.main()
