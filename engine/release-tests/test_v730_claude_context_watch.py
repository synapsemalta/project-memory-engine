# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.3.0: the Claude Code context watch.

Found on a desktop-app chat in a real project: 7.2.1 never asked a Claude
Code chat for a checkpoint by size. The desktop app runs no status line (the only Claude
Code reading), and the meter and 5-tool-call fallback were only verified through Codex's SDK
chat identity. The watch now reads the chat's own transcript and verifies the fallback from
Claude Code's own evidence. All host input here is synthetic; nothing is qualified.
"""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import unittest
import uuid
from unittest import mock

import test_v650_claude_collector as collector
from memory_v65_capacity import resolve_capacity, resolve_claude_capacity
from memory_v65_host import read_claude_transcript
from memory_v65_scheduler import advance

SESSION = 'claude-fixture'
GRANT = {'active': True, 'grant': {'grant_id': '11111111-2222-4333-8444-555555555555', 'granted_ms': 1}}


def iso(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat().replace('+00:00', 'Z')


def reply(used, ms, *, sidechain=False, session=SESSION, model='claude-fixture-model'):
    return {'type': 'assistant', 'sessionId': session, 'isSidechain': sidechain, 'timestamp': iso(ms),
            'version': '2.1.309', 'message': {'model': model, 'role': 'assistant', 'content': [{'type': 'text', 'text': 'x'}],
            'usage': {'input_tokens': 3, 'cache_creation_input_tokens': 1000, 'cache_read_input_tokens': used - 1053,
                      'output_tokens': 50}}}


def write(path, records, tail=b''):
    with open(path, 'wb') as stream:
        for record in records:
            stream.write(json.dumps(record).encode() + b'\n')
        stream.write(tail)


class TranscriptReaderTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='pm730-transcript-')).resolve()
        self.path = self.dir / (SESSION + '.jsonl')
        self.now = 1793650000000

    def tearDown(self):
        for p in self.dir.iterdir():
            p.unlink()
        self.dir.rmdir()

    def read(self, path=None, session=SESSION, **kw):
        return read_claude_transcript(str(path or self.path), session, now_ms=self.now, **kw)

    def test_the_newest_main_chain_reply_is_the_reading_and_subagents_are_skipped(self):
        write(self.path, [{'type': 'user', 'sessionId': SESSION, 'message': {'role': 'user', 'content': 'secret prompt'}},
                          reply(80000, self.now - 9000), reply(120000, self.now - 5000),
                          reply(400000, self.now - 1000, sidechain=True)],
              tail=b'{"type":"assistant","message":')   # a line still being written
        out = self.read()
        self.assertTrue(out['available'], out); self.assertTrue(out['fresh'])
        self.assertEqual(out['sample']['used_tokens'], 120000)
        self.assertIsNone(out['sample']['window_tokens'])
        self.assertEqual(out['sample']['source'], 'claude_transcript_usage')
        self.assertEqual(out['sample']['model'], 'claude-fixture-model')
        self.assertEqual(out['reported_cli_version'], '2.1.309')
        self.assertEqual(out['sample']['timestamp_ms'], self.now - 5000)
        self.assertNotIn('secret prompt', json.dumps(out))
        self.assertFalse(out['native_host_qualified'])
        # the sequence is the reply's end offset in the file, so a newer reply is a newer sample
        first = out['sample']['sequence']
        with open(self.path, 'ab') as stream:
            stream.write(b'"usage":{}}}\n'); stream.write(json.dumps(reply(130000, self.now)).encode() + b'\n')
        later = self.read()
        self.assertEqual(later['sample']['used_tokens'], 130000); self.assertGreater(later['sample']['sequence'], first)

    def test_after_a_compaction_claude_codes_own_marker_gives_the_size_and_the_room(self):
        boundary = lambda trigger, pre, post: {'type': 'system', 'subtype': 'compact_boundary', 'sessionId': SESSION,  # noqa: E731
            'isSidechain': False, 'timestamp': iso(self.now - 2000), 'version': '2.1.309', 'content': 'Conversation compacted',
            'compactMetadata': {'trigger': trigger, 'preTokens': pre, 'postTokens': post, 'durationMs': 1}}
        write(self.path, [reply(150000, self.now - 5000), {'type': 'system', 'subtype': 'compact_boundary',
                          'sessionId': SESSION, 'isSidechain': False}])
        self.assertEqual(self.read()['reason'], 'awaiting_post_compaction')   # a marker without its numbers
        write(self.path, [reply(296000, self.now - 5000), boundary('auto', 300000, 25000)])
        out = self.read()
        self.assertEqual(out['sample']['used_tokens'], 25000); self.assertEqual(out['sample']['source'], 'claude_transcript_compaction')
        self.assertEqual(out['auto_compaction_pre_tokens'], 300000)
        with open(self.path, 'ab') as stream:
            stream.write(json.dumps(reply(30000, self.now)).encode() + b'\n')
        out = self.read()
        self.assertEqual(out['sample']['used_tokens'], 30000); self.assertEqual(out['auto_compaction_pre_tokens'], 300000)
        write(self.path, [reply(296000, self.now - 5000), boundary('manual', 120000, 5000), reply(9000, self.now)])
        self.assertIsNone(self.read()['auto_compaction_pre_tokens'])   # a compaction asked for by hand says nothing about the room

    def test_only_this_chats_own_transcript_is_read(self):
        write(self.path, [reply(50000, self.now)])
        other = self.dir / 'another-chat.jsonl'; write(other, [reply(50000, self.now)])
        self.assertEqual(self.read(other)['reason'], 'transcript_not_this_chat')
        self.assertEqual(self.read(session='another-chat', path=other)['reason'], 'session_mismatch')
        self.assertEqual(read_claude_transcript('relative/' + SESSION + '.jsonl', SESSION, now_ms=self.now)['reason'],
                         'transcript_path_invalid')
        self.assertEqual(read_claude_transcript(None, SESSION, now_ms=self.now)['reason'], 'transcript_path_invalid')
        self.assertEqual(self.read(self.dir / 'gone' / (SESSION + '.jsonl'))['reason'], 'transcript_missing')
        linked_dir = Path(tempfile.mkdtemp(prefix='pm730-link-')).resolve()
        self.addCleanup(lambda: (os.unlink(linked_dir / (SESSION + '.jsonl')), linked_dir.rmdir()))
        os.symlink(self.path, linked_dir / (SESSION + '.jsonl'))
        self.assertFalse(self.read(linked_dir / (SESSION + '.jsonl'))['available'])   # never through a link

    def test_only_the_tail_is_read(self):
        filler = {'type': 'user', 'sessionId': SESSION, 'message': {'role': 'user', 'content': 'y' * 2000}}
        write(self.path, [reply(90000, self.now - 3000)] + [filler] * 40 + [reply(95000, self.now)])
        self.assertEqual(self.read(max_bytes=8192)['sample']['used_tokens'], 95000)
        write(self.path, [reply(90000, self.now - 3000)] + [filler] * 40)
        self.assertEqual(self.read(max_bytes=8192)['reason'], 'no_usage_in_transcript_tail')
        self.assertEqual(self.read()['sample']['used_tokens'], 90000)


class ClaudeCapacityTests(unittest.TestCase):
    def test_a_reported_window_is_used_as_before(self):
        self.assertEqual(resolve_claude_capacity(200000), resolve_capacity(200000))

    def test_an_unknown_window_reports_no_room_and_asks_every_fifth_of_200000(self):
        out = resolve_claude_capacity(None)
        self.assertTrue(out['available']); self.assertIs(out['window_known'], False)
        self.assertIsNone(out['effective_capacity_tokens']); self.assertIsNone(out['context_capacity_tokens'])
        self.assertEqual(out['interval_tokens'], 40000)
        self.assertEqual(resolve_claude_capacity(None, user_cap=60000)['interval_tokens'], 12000)

    def test_the_first_auto_compaction_teaches_the_room(self):
        out = resolve_claude_capacity(None, compaction_floor=310000)
        self.assertEqual(out['effective_capacity_tokens'], 310000); self.assertEqual(out['interval_tokens'], 62000)
        self.assertEqual(out['inputs'][0]['source'], 'confirmed_auto_compaction_floor')


class SchedulerTests(unittest.TestCase):
    def run_chat(self, *, trusted, fallback=True, steps=12, grow=6000, meter=True):
        cap = resolve_claude_capacity(None)
        s, asked, used = {}, [], 20000
        for i in range(1, steps + 1):
            used += grow
            m = ({'available': True, 'fresh': True, 'sample': {'used_tokens': used, 'window_tokens': None,
                  'timestamp_ms': 1000 * i, 'sequence': i, 'model': 'm', 'source': 'claude_transcript_usage'}}
                 if meter else {'available': False, 'fresh': False, 'sample': None, 'reason': 'transcript_missing'})
            d = advance(s, None, {'event': 'PostToolUse', 'tool_name': 'Bash', 'turn_id': 't1', 'tool_response_bytes': 100},
                        m, cap if meter else {'available': False}, now_ms=1000 * i, generation=0, can_checkpoint=True,
                        input_revision=1, meter_quality='unverified',
                        settings={'fallback_verified': fallback, 'stop_enabled': False, 'provisional_meter_trusted': trusted})
            s = d['state']
            if d['action']:
                asked.append((used, d['trigger_reason']))
                break
        return s, asked

    def test_a_windowless_reading_is_kept_without_inventing_a_room(self):
        s, _ = self.run_chat(trusted=True, steps=1)
        self.assertEqual(s['last_sample']['used_tokens'], 26000); self.assertIsNone(s['capacity_baseline'])
        self.assertEqual(s['interval_tokens'], 40000); self.assertNotIn('effective_capacity_tokens', s)

    def test_trusted_reading_asks_by_growth_and_not_every_five_tool_calls(self):
        _, asked = self.run_chat(trusted=True)
        self.assertEqual(asked, [(68000, 'numeric_growth')])   # the first 40,000+ tokens past the first reading (26,000)

    def test_untrusted_reading_keeps_the_tool_gap_fallback(self):
        _, asked = self.run_chat(trusted=False)
        self.assertEqual(asked, [(50000, 'provisional_meter_toolgap')])

    def test_no_verified_fallback_means_no_request_as_in_721(self):
        _, asked = self.run_chat(trusted=False, fallback=False, steps=40)
        self.assertEqual(asked, [])

    def test_no_reading_at_all_uses_the_tool_gap_once_verified(self):
        _, asked = self.run_chat(trusted=True, meter=False)
        self.assertEqual(asked[0][1], 'meter_unavailable_toolgap')


class ClaudeContextWatchWiring(collector.ClaudeWiringTests):
    """The real hook command path in a disposable project; only the Setup switch is stood in for."""
    for _name in [n for n in vars(collector.ClaudeWiringTests) if n.startswith('test')]:
        locals()[_name] = None
    del _name

    def transcript(self, f, used, *, sidechain=False):
        path = getattr(f, 'transcript_file', None)
        if path is None:
            folder = Path(tempfile.mkdtemp(prefix='pm730-claude-')).resolve()
            self.addCleanup(lambda: [p.unlink() for p in folder.iterdir()] and folder.rmdir())
            path = f.transcript_file = folder / (SESSION + '.jsonl')
        with open(path, 'ab') as stream:
            stream.write(json.dumps(reply(used, f.core.now(), sidechain=sidechain)).encode() + b'\n')
        return str(path)

    def tool(self, f, used=None, **kw):
        path = self.transcript(f, used) if used is not None else str(f.transcript_file)
        return self.command(f, transcript_path=path, tool_use_id='toolu_' + uuid.uuid4().hex, **kw)

    def state(self, f):
        return json.loads(self.query(f, 'SELECT state_json FROM pm65_watch', plane='continuity')[0]['state_json'])

    def toolgap_rows(self, f):
        return self.query(f, "SELECT state,evidence_key,evidence_json FROM pm65_compat_evidence WHERE capability='toolgap'",
                          plane='continuity')

    def save(self, f):
        saved = f.core.execute('checkpoint_task', f.helper.checkpoint_request(f))
        self.assertTrue(saved['ok'], saved)
        return saved

    def hooks_installed(self):
        """Claude Code's settings name the hook commands (the throwaway HOME here has none)."""
        import memory_v65_claude_fingerprint as fingerprint
        real = fingerprint.integration_config
        def observed(*args, **kwargs):
            return dict(real(*args, **kwargs), integration_observation_complete=True, hook_entries_present=True)
        return mock.patch.object(fingerprint, 'integration_config', observed)

    def test_a_desktop_chat_is_measured_from_its_transcript(self):
        f = self.fresh()
        out = self.tool(f, 261270)
        state = self.state(f)
        self.assertTrue(state['meter_available'], state)
        self.assertEqual(state['last_sample']['used_tokens'], 261270)
        self.assertEqual(state['last_sample']['source'], 'claude_transcript_usage')
        self.assertEqual(state['interval_tokens'], 40000)
        self.assertNotIn('effective_capacity_tokens', state)
        self.assertFalse(out['operation_result']['data']['checkpoint_due'])   # nothing verified yet: as in 7.2.1

    def test_its_own_evidence_switches_on_requests_and_growth_asks(self):
        f = self.fresh()
        with (f.memory / 'config.yaml').open('a') as stream:   # the 60 s pause after a save would outlast the test
            stream.write('  checkpoint_request_cooldown_seconds: 0\n')
        with mock.patch('memory_v651_standing_grant.claude_code_switch', return_value=GRANT), self.hooks_installed():
            self.tool(f, 20000)
            self.save(f)
            for n in range(5):
                self.tool(f, 21000 + n)
            rows = self.toolgap_rows(f)
            self.assertEqual([r['state'] for r in rows], ['verified_in_use'], rows)
            self.assertTrue(rows[0]['evidence_key'].startswith('claude-code-use:RCPT-'))
            evidence = json.loads(rows[0]['evidence_json'])
            self.assertEqual(evidence['grant_id'], GRANT['grant']['grant_id'])
            self.assertFalse(evidence['native_host_qualified']); self.assertFalse(evidence['source_authority'])
            self.assertEqual(self.query(f, "SELECT capability FROM pm65_compat_evidence WHERE capability!='toolgap'",
                                        plane='continuity'), [])   # nothing else is claimed
            out = self.tool(f, 70000)   # 40,000+ tokens since the saved checkpoint's reading
        data = out['operation_result']['data']
        self.assertTrue(data['checkpoint_due'], data); self.assertEqual(data['trigger_reason'], 'numeric_growth')
        self.assertIn('PROJECT MEMORY CHECKPOINT REQUEST', out['message'])
        self.assertFalse(data['native_host_qualified'])

    def test_without_the_claude_code_switch_nothing_is_verified(self):
        f = self.fresh()
        with (mock.patch('memory_v651_standing_grant.claude_code_switch', return_value={'active': False, 'reason': 'switch_off'}),
              self.hooks_installed()):
            self.tool(f, 20000); self.save(f)
            for n in range(7):
                out = self.tool(f, 21000 + 15000 * n)
        self.assertEqual(self.toolgap_rows(f), [])
        self.assertFalse(out['operation_result']['data']['checkpoint_due'])

    def test_the_first_auto_compaction_teaches_the_room(self):
        f = self.fresh()
        self.tool(f, 296000)
        with open(f.transcript_file, 'ab') as stream:
            stream.write(json.dumps({'type': 'system', 'subtype': 'compact_boundary', 'sessionId': SESSION, 'isSidechain': False,
                'timestamp': iso(f.core.now()), 'compactMetadata': {'trigger': 'auto', 'preTokens': 300000,
                'postTokens': 25000}}).encode() + b'\n')
        self.tool(f)
        state = self.state(f)
        self.assertEqual(state['claude_compaction_floor'], 300000)
        self.assertEqual(state['last_sample']['used_tokens'], 25000)
        self.assertEqual(state['effective_capacity_tokens'], 300000); self.assertEqual(state['interval_tokens'], 60000)


if __name__ == '__main__':
    unittest.main()
