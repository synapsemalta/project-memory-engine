# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Bounded adapter tests. Synthetic JSONL does not qualify native hooks."""
import json
import copy
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
from test_v610_core import SCRIPTS

sys.path.insert(0, str(SCRIPTS))
from memory_v65_adapter_codex import read_meter, normalise_hook, hook_context
from memory_v65_adapter_base import AdapterUnavailable
from memory_v65_meter import timestamp_ms
from memory_v65_capacity import resolve_capacity
from memory_v65_compat import fingerprint, health_report, active_versions


class ActiveVersionTests(unittest.TestCase):
    def test_process_ancestry_and_file_age_are_required(self):
        with tempfile.TemporaryDirectory(prefix='pm650-version-') as directory:
            bundle=Path(directory)/'Codex.app'
            app=bundle/'Contents/MacOS/ChatGPT'
            cli=bundle/'Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex'
            plist=bundle/'Contents/Info.plist'
            for path in (app,cli,plist):
                path.parent.mkdir(parents=True,exist_ok=True);path.write_text('fixture')
                os.utime(path,(1000,1000))
            rows={30:{'pid':30,'ppid':20,'started_at':2000,'executable':cli.as_posix()},
                  20:{'pid':20,'ppid':1,'started_at':2000,'executable':app.as_posix()}}
            versions={'app':{'version':'fixture-app'},'cli':{'version':'fixture-cli'}}
            with mock.patch('memory_v65_compat.installed_versions',return_value=versions):
                result=active_versions(30,process_reader=rows.__getitem__)
                self.assertTrue(result['available'])
                self.assertEqual(result['cli_version'],'fixture-cli')
                os.utime(plist,(3000,3000))
                changed=active_versions(30,process_reader=rows.__getitem__)
                self.assertFalse(changed['available'])
                self.assertEqual(changed['reason'],'runtime_files_changed_since_process_start')

    def test_process_access_denied_is_explicit(self):
        def denied(pid):raise PermissionError('fixture restriction')
        result=active_versions(30,process_reader=denied)
        self.assertFalse(result['available'])
        self.assertEqual(result['reason'],'process_observation_PermissionError')

STAMP = '2026-10-10T12:00:00+00:00'
NOW = timestamp_ms(STAMP)
SESSION = 'fixture-chat'


def token(used, window=256000, **extra):
    value = {'timestamp': STAMP, 'type': 'event_msg', 'payload': {
        'type': 'token_count', 'info': {'last_token_usage': {
            'total_tokens': used, 'input_tokens': used-10, 'output_tokens': 10},
            'total_token_usage': {'total_tokens': 999999999}, 'model_context_window': window}}}
    value.update(extra)
    return value


class MeterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='pm650-meter-')
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)/'rollout.jsonl'
        self.append({'type': 'session_meta', 'payload': {'id': SESSION, 'cli_version': 'fixture-v1'}})

    def append(self, value):
        with self.path.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(value, ensure_ascii=False)+'\n')

    def read(self, cursor=None, **options):
        return read_meter(self.path, SESSION, cursor, now_ms=NOW+100, **options)

    def test_last_usage_not_lifetime_and_unknown_fields_ignored(self):
        value = token(32000, extra_host_field='ignored')
        value['payload']['info']['future_field'] = 'not memory'
        self.append(value)
        result = self.read()
        self.assertEqual(result['sample']['used_tokens'], 32000)
        self.assertTrue(result['fresh'])
        self.assertEqual(result['quality'], 'observed_unqualified')

    def test_incremental_read_and_repeat_have_no_duplicate_sample(self):
        self.append(token(1000))
        first = self.read()
        repeat = self.read(first['cursor'])
        self.assertFalse(repeat['sample_changed'])
        self.append(token(2500))
        second = self.read(repeat['cursor'])
        self.assertEqual(second['sample']['used_tokens'], 2500)
        self.assertTrue(second['sample_changed'])

    def test_newest_bad_usage_never_returns_the_older_good_sample(self):
        self.append(token(1000))
        first = self.read()
        bad = token(4000)
        del bad['payload']['info']['model_context_window']
        self.append(bad)
        second = self.read(first['cursor'])
        self.assertFalse(second['available'])
        self.assertEqual(second['reason'], 'invalid_window')
        self.assertFalse(self.read(second['cursor'])['available'])

    def test_changed_units_and_inconsistent_totals_refuse(self):
        for key, value in (('model_context_window', 256), ('model_context_window', True)):
            with self.subTest(value=value):
                bad = token(1000); bad['payload']['info'][key] = value
                self.append(bad)
                self.assertFalse(self.read()['available'])
        bad = token(1000)
        bad['payload']['info']['last_token_usage']['total_tokens'] = 5
        self.append(bad)
        self.assertEqual(self.read()['reason'], 'inconsistent_token_total')

    def test_malformed_line_cannot_resurrect_old_sample_on_repeat(self):
        self.append(token(1000));first=self.read()
        with self.path.open('a') as stream:stream.write('{not json}\n')
        broken=self.read(first['cursor'])
        self.assertFalse(broken['available'])
        self.assertFalse(self.read(broken['cursor'])['available'])
        self.append(token(3000))
        self.assertTrue(self.read(broken['cursor'])['fresh'])

    def test_corrupt_numeric_cursor_is_unavailable_without_crashing(self):
        self.append(token(1000));first=self.read()
        for value in ([], {'sample': {'used_tokens': 'wrong'}}, {'compaction_count': True}):
            cursor=copy.deepcopy(first['cursor']);cursor['numeric_state']=value
            result=self.read(cursor)
            self.assertFalse(result['available'])
            self.assertEqual(result['reason'],'invalid_numeric_cursor')

    def test_compaction_invalidates_usage_until_next_sample(self):
        self.append(token(100000)); before = self.read()
        self.append({'type': 'compacted', 'payload': {'message': 'never retained'}})
        compacted = self.read(before['cursor'])
        self.assertFalse(compacted['available'])
        self.assertTrue(compacted['awaiting_post_compaction_sample'])
        self.append(token(15000))
        after = self.read(compacted['cursor'])
        self.assertEqual(after['compaction_count'], 1)
        self.assertEqual(after['sample']['used_tokens'], 15000)
        self.append({'type': 'compacted', 'payload': {}})
        self.append(token(16000))
        twice = self.read(after['cursor'])
        self.assertEqual(twice['compaction_count'], 2)
        self.assertNotEqual(twice['last_compaction_offset'], after['last_compaction_offset'])

    def test_partial_line_is_retried_without_duplicate(self):
        self.append(token(1000)); before = self.read()
        encoded = json.dumps(token(3000))+'\n'; halfway = len(encoded)//2
        with self.path.open('a') as stream: stream.write(encoded[:halfway])
        partial = self.read(before['cursor'])
        self.assertFalse(partial['fresh'])
        with self.path.open('a') as stream: stream.write(encoded[halfway:])
        final = self.read(partial['cursor'])
        self.assertTrue(final['fresh'])
        self.assertEqual(final['sample']['used_tokens'], 3000)

    def test_large_history_read_stays_bounded_and_finds_tail(self):
        self.append({'type': 'response_item', 'payload': {'content': 'x'*(3*1048576)}})
        self.append(token(45000))
        result = self.read(max_bytes=4096)
        self.assertLessEqual(result['bytes_read'], 4096)
        self.assertEqual(result['sample']['used_tokens'], 45000)
        self.assertNotIn('content', json.dumps(result['cursor']))

    def test_oversized_in_progress_line_does_not_stall_cursor_forever(self):
        self.append(token(1000)); first = self.read()
        with self.path.open('a') as stream:
            stream.write('x'*10000)
        result = self.read(first['cursor'], max_bytes=1024)
        self.assertGreater(result['cursor']['offset'], first['cursor']['offset'])
        self.assertFalse(result['fresh'])

    def test_large_realistic_session_header_is_supported_boundedly(self):
        self.path.write_text('')
        self.append({'type': 'session_meta', 'payload': {'id': SESSION, 'base_instructions': 'a'*24000}})
        self.append(token(20000))
        result = self.read(max_bytes=65536)
        self.assertTrue(result['available'])
        self.assertLessEqual(result['bytes_read'], 65536)
        self.assertNotIn('base_instructions', json.dumps(result))

    def test_skipped_compaction_or_newer_meter_cannot_revive_prior_usage(self):
        # Exercise small chunking and the real default 1 MiB boundary. A skipped
        # record is not malformed JSON, but still destroys continuity of evidence.
        for budget in (1024, 1048576):
            for kind in ('compacted', 'invalid_newer_meter'):
                with self.subTest(budget=budget, kind=kind):
                    self.path.write_text('')
                    self.append({'type':'session_meta','payload':{'id':SESSION}})
                    self.append(token(10000))
                    prior = self.read()
                    oversized = {'type':'compacted','payload':{'message':'x'*(2*budget)}}
                    if kind == 'invalid_newer_meter':
                        oversized = token(20000)
                        oversized['payload']['info']['model_context_window'] = 'unknown'
                        oversized['payload']['padding'] = 'x'*(2*budget)
                    self.append(oversized)
                    result = prior
                    for _ in range(8):
                        result = self.read(result['cursor'], max_bytes=budget)
                        self.assertLessEqual(result['bytes_read'], budget)
                        self.assertFalse(result['available'])
                        self.assertFalse(result['fresh'])
                        self.assertEqual(result['reason'], 'skipped_transcript_record')
                        if result['caught_up']:
                            break
                    self.assertTrue(result['caught_up'])
                    repeated = self.read(result['cursor'], max_bytes=budget)
                    self.assertFalse(repeated['available'])
                    self.assertEqual(repeated['reason'], 'skipped_transcript_record')
                    self.append(token(3000))
                    recovered = self.read(repeated['cursor'], max_bytes=budget)
                    self.assertTrue(recovered['fresh'])
                    self.assertEqual(recovered['sample']['used_tokens'], 3000)
                    self.assertGreater(recovered['sample']['sequence'], prior['sample']['sequence'])

    def test_valid_sample_after_skipped_prefix_recovers_in_same_window(self):
        self.append(token(10000)); prior = self.read()
        self.append({'type':'compacted','payload':{'message':'x'*2048}})
        self.append(token(3000))
        result = prior
        for _ in range(8):
            result = self.read(result['cursor'], max_bytes=1024)
            self.assertLessEqual(result['bytes_read'], 1024)
            if result['caught_up']:
                break
            self.assertFalse(result['fresh'])
        self.assertTrue(result['caught_up'])
        self.assertTrue(result['fresh'])
        self.assertGreater(result['skipped_record_bytes'], 0)
        self.assertEqual(result['sample']['used_tokens'], 3000)

    def test_foreign_session_and_invalid_header_refuse(self):
        self.append(token(1000))
        self.assertEqual(read_meter(self.path, 'other', now_ms=NOW)['reason'], 'session_mismatch')
        self.path.write_text('[]\n')
        self.assertFalse(self.read()['available'])

    def test_rotated_and_truncated_file_rebases_cursor(self):
        self.append(token(1000)); old = self.read()
        replacement = self.path.with_suffix('.new')
        replacement.write_text(json.dumps({'type':'session_meta','payload':{'id':SESSION}})+'\n')
        replacement.replace(self.path)
        self.append(token(2000))
        result = self.read(old['cursor'])
        self.assertTrue(result['cursor_rebased'])
        self.assertEqual(result['sample']['used_tokens'], 2000)

    def test_future_timestamp_refuses_and_old_sample_is_stale(self):
        self.append(token(1000))
        self.assertFalse(read_meter(self.path, SESSION, now_ms=NOW-10000)['available'])
        self.assertFalse(read_meter(self.path, SESSION, now_ms=NOW+700000)['fresh'])

    def test_hook_normalisation_drops_prompt_and_response_content(self):
        event = {'session_id':SESSION, 'hook_event_name':'PostToolUse', 'tool_name':'Bash',
                 'tool_response':{'text':'private-example'}, 'prompt':'never keep me',
                 'model':'fixture-model', 'new_field':True}
        result = normalise_hook(event, SESSION)
        self.assertGreater(result['tool_response_bytes'], 0)
        self.assertNotIn('private-example', json.dumps(result))
        self.assertNotIn('never keep me', json.dumps(result))
        with self.assertRaises(AdapterUnavailable):
            normalise_hook(event, 'other')
        with self.assertRaises(AdapterUnavailable):
            normalise_hook(dict(event, stop_hook_active='false'))

    def test_hook_budget_uses_bytes_not_characters(self):
        with self.assertRaises(AdapterUnavailable):
            hook_context('界'*500, max_bytes=1200)
        self.assertIn('hookSpecificOutput', hook_context('Save one checkpoint.'))


class CapacityTests(unittest.TestCase):
    def test_capacity_division_and_smallest_observed_limit(self):
        for window, interval in ((256000,51200),(475000,95000),(1000000,200000)):
            self.assertEqual(resolve_capacity(window)['interval_tokens'], interval)
        self.assertEqual(resolve_capacity(475000, configured_limit=450000)['effective_capacity_tokens'],450000)
        self.assertEqual(resolve_capacity(475000, user_cap=1000000)['effective_capacity_tokens'],475000)

    def test_body_prefix_is_not_guessed(self):
        missing = resolve_capacity(475000, configured_limit=200000, limit_scope='body_after_prefix')
        self.assertIn('body_prefix_unknown', missing['unavailable_inputs'])
        known = resolve_capacity(475000, configured_limit=200000, limit_scope='body_after_prefix',prefix_tokens=30000)
        self.assertEqual(known['effective_capacity_tokens'],230000)

    def test_unknown_or_invalid_capacity_never_becomes_475k(self):
        for window in (None, True, '475000', -1):
            self.assertFalse(resolve_capacity(window)['available'])
        self.assertFalse(resolve_capacity(256000, divisor=2)['available'])

    def test_local_health_probe_does_not_claim_native_qualification(self):
        value = fingerprint('fixture-v1', {'app':{'version':'1'},'cli':{'version':'different-namespace'}})
        report = health_report(value, meter={'available':True,'fresh':True,'reason':None})
        self.assertEqual(report['capabilities']['meter']['state'],'unverified')
        self.assertFalse(report['automatic_checkpointing_verified'])
        self.assertFalse(report['native_qualification'])


if __name__ == '__main__':
    unittest.main()
