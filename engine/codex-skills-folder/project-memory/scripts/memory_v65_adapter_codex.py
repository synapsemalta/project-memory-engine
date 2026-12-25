# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Codex M1 adapter: numeric meter and documented hook field normalisation.

A successful parse is an observation, never native lifecycle qualification.
Transcript formats are unstable; unsupported data returns an explicit failure.
"""
from __future__ import annotations
import copy
import hashlib
import json
from pathlib import Path
import time
from memory_v65_adapter_base import (AdapterUnavailable, identifier, integer,
                                    usage_pair, unavailable, capacity_baseline)
from memory_v65_meter import read_window, timestamp_ms

ADAPTER_VERSION = '6.5.0-s9.3'
EVENTS = {'SessionStart', 'UserPromptSubmit', 'PostToolUse', 'PreCompact',
          'PostCompact', 'Stop', 'Interrupt'}
SAFE_META_TEXT = ('model', 'source', 'turn_id', 'tool_use_id', 'trigger')


def normalise_hook(event, expected_session=None):
    if not isinstance(event, dict):
        raise AdapterUnavailable('event_not_object')
    session = identifier(event.get('session_id'), 'session_id')
    if expected_session is not None and session != expected_session:
        raise AdapterUnavailable('session_mismatch')
    name = event.get('hook_event_name')
    if name not in EVENTS:
        raise AdapterUnavailable('unsupported_event')
    result = {'contract_version': 1, 'host': 'codex', 'event': name,
              'session_id': session, 'host_session_key': 'codex:'+session,
              'agent_id': identifier(event.get('agent_id', 'root'), 'agent_id'),
              'authority': 'observation_only'}
    for key in SAFE_META_TEXT:
        if event.get(key) is not None:
            result[key] = identifier(event[key], key, maximum=256)
    if event.get('trigger') not in (None, 'manual', 'auto'):
        raise AdapterUnavailable('unsupported_trigger')
    if 'stop_hook_active' in event:
        if type(event['stop_hook_active']) is not bool:
            raise AdapterUnavailable('invalid_stop_hook_active')
        result['stop_hook_active'] = event['stop_hook_active']
    if event.get('transcript_path') is not None:
        path = identifier(event['transcript_path'], 'transcript_path', maximum=4096)
        if not Path(path).is_absolute():
            raise AdapterUnavailable('transcript_path_not_absolute')
        result['transcript_path'] = path
    if name == 'UserPromptSubmit':
        # 6.6.8 (F62): one closed importance code; the prompt itself is never kept.
        from memory_v65_priority import cue
        code = cue(event.get('prompt'))
        if code:
            result['priority_cue'] = code
    if name == 'PostToolUse':
        result['tool_name'] = identifier(event.get('tool_name'), 'tool_name', maximum=256)
        # Nothing from a prompt or tool response is retained in the normalised event.
        try:
            result['tool_response_bytes'] = len(json.dumps(event.get('tool_response'),
                ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8'))
        except (ValueError, TypeError, UnicodeError) as error:
            raise AdapterUnavailable('invalid_tool_response') from error
    return result


def hook_context(text, max_bytes=1200):
    if not isinstance(text, str) or len(text.encode('utf-8')) > max_bytes:
        raise AdapterUnavailable('hook_context_budget_exceeded')
    return {'hookSpecificOutput': {'hookEventName': 'PostToolUse',
                                  'additionalContext': text}}


def _token_record(record, offset, model):
    payload = record.get('payload') or {}
    info = payload.get('info')
    if not isinstance(info, dict):
        raise AdapterUnavailable('missing_token_info')
    last = info.get('last_token_usage')
    if not isinstance(last, dict):
        raise AdapterUnavailable('missing_last_token_usage')
    used, window = usage_pair(last.get('total_tokens'), info.get('model_context_window'))
    if 'input_tokens' in last and 'output_tokens' in last:
        incoming = integer(last['input_tokens'], 'input_tokens')
        outgoing = integer(last['output_tokens'], 'output_tokens')
        if incoming + outgoing != used:
            raise AdapterUnavailable('inconsistent_token_total')
    when = timestamp_ms(record.get('timestamp'))
    if when is None:
        raise AdapterUnavailable('invalid_sample_timestamp')
    return {'used_tokens': used, 'window_tokens': window, 'timestamp_ms': when,
            'sequence': offset, 'model': model, 'source': 'codex_rollout_last_usage'}


def _response_record(record, offset, state, session, turn):
    """Current response usage can precede the corresponding token_count event.

    Only native-bound recovery opts in. The window is inherited from a valid
    same-model window-bearing sample, never from cumulative or rejected usage.
    """
    payload = record.get('payload') or {}
    if (not isinstance(payload, dict) or state.get('turn_id') != turn
            or any(payload.get(k) != v for k, v in (
                ('thread_id', session), ('session_id', session),
                ('turn_id', turn), ('root_turn_id', turn)))):
        raise AdapterUnavailable('response_usage_identity_mismatch')
    identifier(payload.get('response_id'), 'response_id', 256)
    baseline = state.get('capacity_baseline')
    if (state.get('response_window_valid') is not True or not baseline
            or not state.get('model') or baseline['model'] != state['model']):
        raise AdapterUnavailable('response_usage_window_unavailable')
    marker, marked = state.get('last_compaction_offset'), state.get('last_compaction_ms')
    when = timestamp_ms(record.get('timestamp'))
    # A restart need not follow a compaction. Exact native turn identity and a
    # valid window sample from this turn still bound ordinary response usage.
    # Once a compaction is observed, its time/byte boundary remains mandatory.
    uncompacted = (marker is None and marked is None and state.get('compaction_count', 0) == 0
                   and not state.get('awaiting_post_compaction', False))
    if (when is None or (not uncompacted and
            (type(marker) is not int or offset <= marker or type(marked) is not int or when < marked))):
        raise AdapterUnavailable('response_usage_compaction_boundary_missing')
    usage = payload.get('usage')
    if not isinstance(usage, dict):
        raise AdapterUnavailable('missing_response_usage')
    keys = ('input_tokens', 'cached_input_tokens', 'cache_write_input_tokens',
            'output_tokens', 'reasoning_output_tokens', 'total_tokens')
    counts = {key: integer(usage.get(key), key) for key in keys}
    used, window = usage_pair(counts['total_tokens'], baseline['window_tokens'])
    if (counts['input_tokens'] <= 0 or counts['input_tokens'] + counts['output_tokens'] != used
            or counts['cached_input_tokens'] > counts['input_tokens']
            or counts['cache_write_input_tokens'] > counts['input_tokens']
            or counts['reasoning_output_tokens'] > counts['output_tokens']):
        raise AdapterUnavailable('inconsistent_response_usage')
    return {'used_tokens': used, 'window_tokens': window, 'timestamp_ms': when,
            'sequence': offset, 'model': state['model'], 'source': 'codex_rollout_response_usage'}


def read_meter(path, expected_session, cursor=None, *, now_ms=None, max_bytes=1048576,
               stale_after_ms=600000, native_turn_id=None):
    now_ms = int(time.time()*1000) if now_ms is None else now_ms
    try:
        identifier(expected_session, 'session_id')
        if native_turn_id is not None:
            identifier(native_turn_id, 'native_turn_id')
        window = read_window(path, expected_session, cursor, max_bytes)
    except (OSError, ValueError) as error:
        return unavailable(str(error) if isinstance(error, ValueError) else
                           'transcript_read_' + type(error).__name__, cursor=None)
    prior = window['prior_state']
    try:
        if not isinstance(prior, dict):
            raise AdapterUnavailable('invalid_numeric_cursor')
        prior_sample = prior.get('sample')
        if prior_sample is not None:
            if not isinstance(prior_sample, dict):
                raise AdapterUnavailable('invalid_numeric_cursor')
            usage_pair(prior_sample.get('used_tokens'), prior_sample.get('window_tokens'))
            integer(prior_sample.get('timestamp_ms'), 'timestamp_ms')
            integer(prior_sample.get('sequence'), 'sequence')
            if set(prior_sample) != {'used_tokens','window_tokens','timestamp_ms','sequence','model','source'}:
                raise AdapterUnavailable('invalid_numeric_cursor')
        prior_capacity=capacity_baseline(None,prior.get('capacity_baseline'))
        if prior_capacity is None:prior_capacity=capacity_baseline(prior_sample)
        if window['cursor_rebased'] and isinstance(cursor,dict):
            old=cursor.get('numeric_state')
            if isinstance(old,dict):
                # Rotation invalidates byte offsets and usage, not the last
                # explained model/window for this already-bound session.
                prior_capacity=capacity_baseline(None,old.get('capacity_baseline'))
                if prior_capacity is None:prior_capacity=capacity_baseline(old.get('sample'))
        integer(prior.get('compaction_count', 0), 'compaction_count')
        if type(prior.get('awaiting_post_compaction', False)) is not bool:
            raise AdapterUnavailable('invalid_numeric_cursor')
        if prior.get('last_compaction_offset') is not None:
            integer(prior['last_compaction_offset'], 'last_compaction_offset')
        if prior.get('last_compaction_ms') is not None:
            integer(prior['last_compaction_ms'], 'last_compaction_ms')
        if type(prior.get('response_window_valid', False)) is not bool:
            raise AdapterUnavailable('invalid_numeric_cursor')
        for key in ('model', 'reason', 'recorded_cli_version', 'turn_id'):
            if prior.get(key) is not None:
                identifier(prior[key], key, maximum=256)
    except AdapterUnavailable:
        return unavailable('invalid_numeric_cursor', cursor=None)
    state = {k:copy.deepcopy(v) for k,v in prior.items() if k in
             {'sample','model','last_compaction_offset','compaction_count',
              'awaiting_post_compaction','reason','recorded_cli_version',
              'turn_id','last_compaction_ms','response_window_valid'}}
    state.setdefault('sample', None)
    state.setdefault('model', None)
    state.setdefault('last_compaction_offset', None)
    state.setdefault('compaction_count', 0)
    state.setdefault('awaiting_post_compaction', False)
    state.setdefault('reason', 'no_token_sample')
    state.setdefault('response_window_valid', False)
    if window['cursor_rebased']:
        state['response_window_valid'] = False
    state['capacity_baseline']=prior_capacity
    # The header describes the writer when that metadata was recorded. It does
    # not by itself prove the currently running app's version after a restart.
    cli = window['header'].get('cli_version')
    state['recorded_cli_version'] = cli if isinstance(cli, str) and len(cli) < 128 else None
    if window['skipped_record_bytes']:
        # The discarded record may have contained compaction or newer usage.
        # Persist the loss of the old sample across later catch-up/empty reads.
        # A discarded prefix precedes all records below. The reader can also
        # discard a full oversized chunk, but only with no complete records in
        # that window. Therefore only a parsed sample after the gap may restore it.
        state.update(sample=None, reason='skipped_transcript_record', response_window_valid=False)
    new_sample = False
    for offset, record in window['records']:
        kind, payload = record.get('type'), record.get('payload')
        if kind == 'session_meta':
            if not isinstance(payload, dict) or payload.get('id') != expected_session:
                return unavailable('session_changed_inside_transcript', cursor=None)
            cli = payload.get('cli_version')
            if isinstance(cli, str) and len(cli) < 128:
                state['recorded_cli_version'] = cli
        elif kind == 'turn_context':
            model = payload.get('model') if isinstance(payload, dict) else None
            turn = payload.get('turn_id') if isinstance(payload, dict) else None
            try:
                identifier(model, 'model', 256)
            except AdapterUnavailable:
                model = None
            try:
                identifier(turn, 'turn_id')
            except AdapterUnavailable:
                turn = None
            if (model is None or turn is None or model != state['model']
                    or turn != state.get('turn_id')):
                state.update(sample=None, response_window_valid=False,
                             reason='awaiting_usage_for_context')
            state['turn_id'], state['model'] = turn, model
        elif kind == 'compacted':
            state.update(sample=None, last_compaction_offset=offset,
                         last_compaction_ms=timestamp_ms(record.get('timestamp')),
                         compaction_count=state['compaction_count']+1,
                         awaiting_post_compaction=True, reason='awaiting_post_compaction_sample')
        elif kind == 'event_msg' and isinstance(payload, dict) and payload.get('type') == 'token_count':
            # A rejected total never teaches us a window. It can still reveal
            # an explicit window change, which invalidates prior inheritance.
            info = payload.get('info')
            observed_window = info.get('model_context_window') if isinstance(info, dict) else None
            baseline = state.get('capacity_baseline')
            if (type(observed_window) is not int or not baseline
                    or observed_window != baseline['window_tokens']):
                state['response_window_valid'] = False
            try:
                sample = _token_record(record, offset, state['model'])
                if sample['timestamp_ms'] > now_ms + 5000:
                    raise AdapterUnavailable('sample_clock_ahead')
                baseline=capacity_baseline(sample,state['capacity_baseline'])
                state.update(sample=sample, capacity_baseline=baseline, awaiting_post_compaction=False, reason=None,
                             response_window_valid=bool(state['model'] and baseline['model'] == state['model']))
                new_sample = True
            except AdapterUnavailable as error:
                # A malformed newer sample must not resurrect an older good one.
                state.update(sample=None, reason=error.reason)
        elif kind == 'token_usage_record' and native_turn_id is not None:
            try:
                sample = _response_record(record, offset, state, expected_session, native_turn_id)
                if sample['timestamp_ms'] > now_ms + 5000:
                    raise AdapterUnavailable('sample_clock_ahead')
                state.update(sample=sample, awaiting_post_compaction=False, reason=None)
                new_sample = True
            except AdapterUnavailable as error:
                state.update(sample=None, reason=error.reason)
    if window['malformed_records']:
        # A corrupt unseen record might have been a newer meter or compaction.
        # Persist the invalidation until an actual new valid sample arrives.
        state.update(sample=None, reason='malformed_transcript_record', response_window_valid=False)
    result_cursor = window['cursor']
    result_cursor['numeric_state'] = state
    sample = state['sample']
    age = max(0, now_ms-sample['timestamp_ms']) if sample else None
    fresh = bool(sample and age <= stale_after_ms and window['caught_up']
                 and not window['malformed_records'] and not window['partial_or_skipped_line'])
    return {'contract_version': 1, 'available': sample is not None,
            'authority': 'observation_only', 'quality': 'observed_unqualified',
            'reason': state['reason'], 'sample': sample,
            'sample_changed': new_sample, 'fresh': fresh, 'sample_age_ms': age,
            'last_compaction_offset': state['last_compaction_offset'],
            'compaction_count': state['compaction_count'],
            'awaiting_post_compaction_sample': state['awaiting_post_compaction'],
            'recorded_cli_version': state['recorded_cli_version'],
            'bytes_read': window['bytes_read'], 'caught_up': window['caught_up'],
            'cursor_rebased': window['cursor_rebased'],
            'malformed_records': window['malformed_records'],
            'skipped_record_bytes': window['skipped_record_bytes'], 'cursor': result_cursor}
