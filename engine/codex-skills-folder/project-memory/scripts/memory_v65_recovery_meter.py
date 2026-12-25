# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Bounded Codex meter refresh at a native recovery-read boundary.

Only a real command-path hook can retain a transcript locator. Only matching
SDK chat identity can use it. Refreshing numeric metadata does not create a
hook event, acknowledge a compaction, reset a generation or grant authority.
"""
import copy
from pathlib import Path
from memory_v65_adapter_base import AdapterUnavailable, capacity_baseline
from memory_v65_adapter_codex import read_meter
from memory_v65_capabilities import command_path_origin


def remember_source(control, state, event, meter, episode_id):
    if event.get('host') != 'codex' or not command_path_origin(control, event):
        return
    path = event.get('transcript_path')
    cursor = meter.get('cursor') or {}
    if (type(path) is not str or not Path(path).is_absolute()
            or type(cursor.get('file_identity')) is not list):
        state.pop('recovery_meter_source', None)
        return
    state['recovery_meter_source'] = {'format': 1, 'host_session_key': control.r['host_session_key'],
        'agent_id': control.r['agent_id'], 'episode_id': episode_id,
        'path': path, 'file_identity': copy.deepcopy(cursor['file_identity'])}


def refresh(control, state, episode_id, *, invocation=None):
    """Return an ephemeral numeric view; leave hook/episode state unchanged."""
    c, r = control.c, control.r
    native = getattr(c, 'native_request_identity', None)
    source = state.get('recovery_meter_source')
    if (type(native) is not dict or type(native.get('thread_id')) is not str
            or type(native.get('turn_id')) is not str or not native['turn_id']
            or r['host_session_key'] != 'codex:' + native['thread_id']
            or r['agent_id'] != 'root' or type(source) is not dict):
        return state
    if (source.get('format') != 1 or source.get('host_session_key') != r['host_session_key']
            or source.get('agent_id') != r['agent_id'] or source.get('episode_id') != episode_id
            or type(source.get('path')) is not str or not Path(source['path']).is_absolute()):
        return state
    cursor = state.get('episode_meter_cursor') or {}
    episode_cursor = state.get('episode_cursor') or {}
    episode = episode_cursor.get('latest_episode') or {}
    marker = episode.get('marker_seen') or episode_cursor.get('marker')
    if (episode.get('episode_id') != episode_id or not episode.get('reset_receipt_id')
            or state.get('episode_pending') or state.get('reset_pending')
            or type(marker) is not dict
            or marker.get('file_identity') != source.get('file_identity')
            or cursor.get('file_identity') != source.get('file_identity')):
        return state
    # One bounded read per outer API invocation, including its error-accounting
    # boundary. The Foundation is invocation-local; no sample survives a call.
    owner = invocation if invocation is not None else control.f
    key = (r['task_run_id'], r['context_generation'], episode_id, source['path'])
    cached = getattr(owner, 'pm65_recovery_meter_refresh', None)
    if cached is not None and cached[0] == key:
        meter = cached[1]
    else:
        meter = read_meter(source['path'], native['thread_id'], cursor,
            now_ms=c.now(), stale_after_ms=30000, native_turn_id=native['turn_id'])
        owner.pm65_recovery_meter_refresh = (key, meter)
    result = dict(state)
    result['recovery_meter'] = {'episode_id': episode_id, 'available': False,
        'fresh': False, 'after_episode': False, 'sample': {}}
    observed_cursor = meter.get('cursor') or {}
    control.need(meter.get('reason') not in {'session_mismatch', 'session_changed_inside_transcript'},
        'RECOVERY_REQUIRED', 'The bound recovery meter source changed its chat identity.')
    if not observed_cursor:
        return result
    control.need(not meter.get('cursor_rebased') and observed_cursor.get('file_identity') == source['file_identity'],
        'RECOVERY_REQUIRED', 'The bound recovery meter source changed; a real hook must restore episode correlation.')
    # Seeing another marker does not authorize assigning it to this generation.
    # A positive marker observation wins even when trailing data is incomplete.
    control.need(meter.get('last_compaction_offset') == marker.get('offset'),
        'EPISODE_RESET_PENDING', 'A newer or different compaction needs its own lifecycle acknowledgement.')
    if (not meter.get('caught_up') or meter.get('malformed_records')
            or meter.get('skipped_record_bytes')):
        return result
    sample = meter.get('sample') or {}
    if not meter.get('available'):
        return result
    try:
        capacity_baseline(sample, state.get('capacity_baseline'))
    except AdapterUnavailable:
        return result
    confirmed = episode.get('confirmed_ms')
    after = (type(confirmed) is int and type(sample.get('timestamp_ms')) is int
        and sample['timestamp_ms'] >= confirmed and sample.get('sequence') != episode.get('pre_sample_seq'))
    # A restart can retain an older marker. Only this episode's own observed
    # compaction marker proves that a sample preceding its hook is post-compact.
    if episode.get('marker_seen') is not None and marker.get('offset') is not None:
        after = (type(sample.get('sequence')) is int and sample['sequence'] > marker['offset'])
    result['recovery_meter'] = {'episode_id': episode_id, 'available': True,
        'fresh': meter.get('fresh') is True, 'after_episode': after,
        'sample': {k: sample[k] for k in ('sequence', 'used_tokens', 'window_tokens', 'timestamp_ms')}}
    return result
