# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Response-usage ordering observed in H; all identities/stores here are synthetic."""
import copy
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from test_v650_meter import read_meter, token, NOW, STAMP
import test_v650_recovery_meter_refresh as refresh_cases
import test_v650_recovery_fit as fit_cases
import test_v650_watch as watch_cases
import test_v650_lifecycle as lifecycle_cases
from test_v620_m1 import M1Fixture

CHAT = 'm1-fixture-chat'
TURN = 'test-current-turn'
MODEL = 'fixture-known-model'


def response_usage(stamp=STAMP, **changes):
    value = {'timestamp': stamp, 'type': 'token_usage_record', 'payload': {
        'thread_id': CHAT, 'session_id': CHAT, 'turn_id': TURN, 'root_turn_id': TURN,
        'response_id': 'resp_fixture', 'usage': {'input_tokens': 45891,
            'cached_input_tokens': 24832, 'cache_write_input_tokens': 0,
            'output_tokens': 780, 'reasoning_output_tokens': 204, 'total_tokens': 46671},
        'turn_token_usage': {'total_tokens': 888888888},
        'thread_token_usage': {'total_tokens': 999999999}}}
    value['payload'].update(changes)
    return value


def post_compact_total(stamp=STAMP, window=475000):
    row = token(35418, window=window, timestamp=stamp)
    row['payload']['info']['last_token_usage'] = {
        'input_tokens': 0, 'cached_input_tokens': 0, 'cache_write_input_tokens': 0,
        'output_tokens': 0, 'reasoning_output_tokens': 0, 'total_tokens': 35418}
    return row


class ResponseUsageMeterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='pm650-response-usage-')
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)/'rollout.jsonl'
        for row in ({'type': 'session_meta', 'payload': {'id': CHAT}},
                    {'type': 'turn_context', 'payload': {'model': MODEL, 'turn_id': TURN}},
                    token(210000, window=475000)):
            self.append(row)
        self.before = read_meter(self.path, CHAT, now_ms=NOW+100)
        self.append({'timestamp': STAMP, 'type': 'compacted', 'payload': {}})
        self.append(post_compact_total())
        self.compacted = read_meter(self.path, CHAT, self.before['cursor'], now_ms=NOW+100)
        self.assertFalse(self.compacted['available'])

    def append(self, row):
        with self.path.open('a') as stream:
            stream.write(json.dumps(row)+'\n')

    def read(self, cursor=None, **kw):
        return read_meter(self.path, CHAT, cursor or self.compacted['cursor'],
                          now_ms=NOW+100, native_turn_id=TURN, **kw)

    def test_response_usage_before_tool_result_supplies_ordinary_usage(self):
        self.append(response_usage())
        out = self.read()
        self.assertTrue(out['fresh'], out)
        self.assertEqual(out['sample']['used_tokens'], 46671)
        self.assertEqual(out['sample']['window_tokens'], 475000)
        self.assertEqual(out['sample']['source'], 'codex_rollout_response_usage')
        self.assertEqual(out['quality'], 'observed_unqualified')

    def test_current_turn_response_usage_without_any_compaction_keeps_the_known_window(self):
        # Keep the genuine no-compaction prefix of this disposable transcript.
        self.path.write_bytes(b'\n'.join(self.path.read_bytes().splitlines()[:3])+b'\n')
        row=response_usage();row['payload']['usage'].update(input_tokens=211891,total_tokens=212671)
        self.append(row)
        out=self.read(self.before['cursor'])
        self.assertTrue(out['fresh'],out)
        self.assertIsNone(out['last_compaction_offset'])
        self.assertEqual(out['compaction_count'],0)
        self.assertEqual(out['sample']['used_tokens'],212671)
        self.assertEqual(out['sample']['window_tokens'],475000)
        self.assertEqual(out['quality'],'observed_unqualified')

    def test_no_compaction_response_still_needs_this_turns_window_sample(self):
        self.path.write_bytes(b'\n'.join(self.path.read_bytes().splitlines()[:3])+b'\n')
        self.append({'type':'turn_context','payload':{'model':MODEL,'turn_id':'new-fixture-turn'}})
        self.append(response_usage(turn_id='new-fixture-turn',root_turn_id='new-fixture-turn'))
        out=read_meter(self.path,CHAT,self.before['cursor'],now_ms=NOW+100,native_turn_id='new-fixture-turn')
        self.assertFalse(out['available'])
        self.assertEqual(out['reason'],'response_usage_window_unavailable')

    def test_ordinary_reader_does_not_use_response_usage(self):
        self.append(response_usage())
        out = read_meter(self.path, CHAT, self.compacted['cursor'], now_ms=NOW+100)
        self.assertFalse(out['available'])
        self.assertEqual(out['reason'], 'inconsistent_token_total')

    def test_each_foreign_identity_refuses(self):
        for field in ('thread_id', 'session_id', 'turn_id', 'root_turn_id'):
            with self.subTest(field=field):
                self.append(response_usage(**{field: 'foreign'}))
                self.assertFalse(self.read()['available'])

    def test_counter_types_subsets_and_sum_are_validated(self):
        for field, value in [('input_tokens', True), ('output_tokens', -1),
                             ('total_tokens', 46672), ('cached_input_tokens', 50000),
                             ('reasoning_output_tokens', 781), ('cache_write_input_tokens', None)]:
            with self.subTest(field=field, value=value):
                row = response_usage(); row['payload']['usage'][field] = value
                self.append(row)
                self.assertFalse(self.read()['available'])

    def test_intervening_window_change_does_not_inherit_old_window(self):
        self.append(post_compact_total(window=1000000))
        self.append(response_usage())
        self.assertFalse(self.read()['available'])

    def test_intervening_model_change_does_not_inherit_old_window(self):
        self.append({'type': 'turn_context', 'payload': {'model': 'new-model', 'turn_id': TURN}})
        self.append(response_usage())
        self.assertFalse(self.read()['available'])

    def test_missing_model_cannot_be_relearned_from_an_old_baseline(self):
        self.append({'type': 'turn_context', 'payload': {'turn_id': TURN}})
        self.append(token(45000, window=475000))
        self.append(response_usage())
        self.assertFalse(self.read()['available'])

    def test_ordinary_model_only_context_still_explains_a_window_change(self):
        self.append({'type': 'turn_context', 'payload': {'model': 'new-model'}})
        self.append(token(47000, window=1000000))
        normal = read_meter(self.path, CHAT, self.compacted['cursor'], now_ms=NOW+100)
        self.assertTrue(normal['fresh'], normal)
        self.assertEqual(normal['sample']['model'], 'new-model')
        self.assertEqual(normal['sample']['window_tokens'], 1000000)
        self.append(response_usage())
        self.assertFalse(self.read(normal['cursor'])['available'])

    def test_nonobject_turn_context_disarms_window_inheritance(self):
        prefix = self.path.read_bytes()
        for payload in (None, [], 'invalid'):
            with self.subTest(payload=payload):
                self.path.write_bytes(prefix)
                self.append({'type': 'turn_context', 'payload': payload})
                self.append(response_usage())
                self.assertFalse(self.read()['available'])

    def test_context_change_after_response_invalidates_the_sample(self):
        prefix = self.path.read_bytes()
        for payload in ({'model': 'changed-model', 'turn_id': TURN},
                        {'model': MODEL, 'turn_id': 'changed-turn'},
                        {'turn_id': TURN}, None):
            with self.subTest(payload=payload):
                self.path.write_bytes(prefix)
                self.append(response_usage())
                self.assertTrue(self.read()['fresh'])
                self.append({'type': 'turn_context', 'payload': payload})
                self.assertFalse(self.read()['available'])

    def test_response_record_retains_staleness_and_clock_checks(self):
        self.append(response_usage())
        stale = read_meter(self.path, CHAT, self.compacted['cursor'],
                          now_ms=NOW+31000, stale_after_ms=30000, native_turn_id=TURN)
        self.assertFalse(stale['fresh'])
        self.append(response_usage(stamp='2026-10-10T12:01:00+00:00'))
        self.assertFalse(self.read()['available'])

    def test_skipped_record_disables_window_inheritance(self):
        self.append({'type': 'response_item', 'payload': {'padding': 'x'*20000}})
        self.append(response_usage())
        out = self.compacted
        for _ in range(30):
            out = self.read(out['cursor'], max_bytes=1024)
            self.assertFalse(out['available'])
            if out['caught_up']:
                break
        self.assertTrue(out['caught_up'])
        self.assertFalse(self.read(out['cursor'])['available'])

    def test_malformed_gap_stays_invalid_until_normal_window_sample(self):
        with self.path.open('a') as stream:
            stream.write('{broken}\n')
        bad = self.read()
        self.append(response_usage())
        again = self.read(bad['cursor'])
        self.assertFalse(again['available'])
        self.append(token(47000, window=475000))
        normal = self.read(again['cursor'])
        self.assertTrue(normal['fresh'])
        self.append(response_usage())
        self.assertTrue(self.read(normal['cursor'])['fresh'])

    def test_lost_or_old_cursor_cannot_inherit_an_unproven_window(self):
        cursor = copy.deepcopy(self.compacted['cursor'])
        cursor['numeric_state'].pop('response_window_valid', None)
        self.append(response_usage())
        self.assertFalse(self.read(cursor)['available'])

    def test_sample_must_follow_marker_in_time_and_bytes(self):
        row = response_usage(stamp='2026-10-10T11:59:59+00:00')
        self.append(row)
        self.assertFalse(self.read()['available'])
        self.append(response_usage())
        self.append({'timestamp': STAMP, 'type': 'compacted', 'payload': {}})
        self.assertFalse(self.read()['available'])


class ResponseUsageRecoveryTests(M1Fixture):
    def test_restart_without_compaction_prepares_from_fresh_native_response_usage(self):
        helper=fit_cases.RecoveryFitTests();self.addCleanup(helper.doCleanups)
        original=watch_cases.WatchTests.sample
        def sample(owner,f,used,window=256000):
            with f.transcript.open('a') as stream:
                stream.write(json.dumps({'type':'turn_context','payload':{'model':MODEL,'turn_id':TURN}})+'\n')
            return original(owner,f,used,window)
        with mock.patch.object(watch_cases.WatchTests,'sample',sample):
            f=helper.fresh(450000,window=475000,restart=True)
        self.assertNotIn('"compacted"',f.transcript.read_text())
        self.assertIn('PROJECT MEMORY RECOVERY',f.card['message'])
        before=f.cards.ledger(f)
        generations=self.query(f,'SELECT * FROM pm65_compaction_episodes',plane='continuity')
        row=response_usage(datetime.now(timezone.utc).isoformat())
        row['payload']['usage'].update(input_tokens=187400,output_tokens=825,total_tokens=188225)
        with f.transcript.open('a') as stream:stream.write(json.dumps(row)+'\n')
        ref=json.loads(next(line[len('Active request: '):] for line in f.card['message'].splitlines()
            if line.startswith('Active request: ')))
        result,size=helper.call(f,'memory_prepare_context',helper.prepare_request(f,
            active_request_ref=ref,recovery_episode_id=f.episode))
        self.assertTrue(result['ok'],result)
        self.assertTrue(result['data']['required_complete'])
        self.assertTrue(result['data']['current_request_bound'])
        after=f.cards.ledger(f);allowance=json.loads(after['allowance_json'])
        self.assertEqual(allowance['basis'],'fresh_occupancy')
        self.assertEqual(allowance['occupancy_tokens'],188225)
        self.assertEqual(allowance['max_bytes'],27000)
        self.assertEqual(after['charged_bytes'],before['charged_bytes']+size+600)
        self.assertLessEqual(after['charged_bytes'],27000)
        self.assertEqual(after['reserved_bytes'],0)
        self.assertEqual(after['state'],'prepared')
        finished=self.query(f,'SELECT * FROM pm65_compaction_episodes',plane='continuity')
        for field in ('episode_id','seq','reset_operation_id','reset_receipt_id','reset_request_json'):
            self.assertEqual([row[field] for row in finished],[row[field] for row in generations])
        self.assertTrue(all(row['state']=='recovered' for row in finished))

    def test_first_recovery_succeeds_without_a_later_token_count_or_hook(self):
        helper = refresh_cases.RecoveryMeterRefreshTests(); self.addCleanup(helper.doCleanups)
        original = watch_cases.WatchTests.sample
        def sample(owner, f, used, window=256000):
            with f.transcript.open('a') as stream:
                stream.write(json.dumps({'type': 'turn_context', 'payload': {
                    'model': MODEL, 'turn_id': TURN}})+'\n')
            return original(owner, f, used, window)
        def marker(owner, f):
            with f.transcript.open('a') as stream:
                stream.write(json.dumps({'timestamp': datetime.now(timezone.utc).isoformat(),
                    'type': 'compacted', 'payload': {}})+'\n')
        with mock.patch.object(watch_cases.WatchTests, 'sample', sample), mock.patch.object(lifecycle_cases.LifecycleTests, 'marker', marker):
            f = helper.fresh()
        before = f.cards.ledger(f)
        with f.transcript.open('a') as stream:
            stream.write(json.dumps(response_usage(datetime.now(timezone.utc).isoformat()))+'\n')
        result, size = helper.prepare(f)
        self.assertTrue(result['ok'], result)
        self.assertTrue(result['data']['required_complete'])
        self.assertTrue(result['data']['current_request_bound'])
        self.assertTrue(result['data']['checkpoint']['support_eligible'])
        after = f.cards.ledger(f)
        allowance = json.loads(after['allowance_json'])
        self.assertEqual(allowance['basis'], 'fresh_occupancy')
        self.assertEqual(allowance['occupancy_tokens'], 46671)
        self.assertEqual(allowance['max_bytes'], 15360)
        self.assertEqual(after['charged_bytes'], before['charged_bytes']+size+600)
        self.assertEqual(after['reserved_bytes'], 0)
        self.assertEqual(after['state'], 'prepared')


if __name__ == '__main__':
    unittest.main()
