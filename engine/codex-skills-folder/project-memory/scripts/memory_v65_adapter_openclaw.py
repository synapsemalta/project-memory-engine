# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""OpenClaw observations, from Project Memory's own OpenClaw plugin through Project Memory Setup's dispatcher.

The plugin turns OpenClaw's plugin hooks into these events and sends identity and numbers only: the chat's session
(OpenClaw's session UUID, followed by "." and its lifecycle revision once the session was reset with /new or
/reset), the workspace folder, the run id (one per message from the person), a message's importance cue (one
closed code, read by the plugin with the engine's own rules), tool names and ids, a tool result's size, and the
token counts OpenClaw itself reports. It never sends message text or tool results.

No model, database or host setting is touched here. An observation never establishes trusted MCP identity, hook
delivery, scheduler permission or a native qualification.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import platform
import re
import sys

from memory_v65_adapter_base import (ADAPTER_CONTRACT, AdapterUnavailable, identifier, integer, unavailable,
                                     usage_pair)

ADAPTER_VERSION = '7.7.0-openclaw-1'
SOURCE = 'project-memory-openclaw'
EVENTS = frozenset({'SessionStart', 'UserPromptSubmit', 'PostToolUse', 'Stop', 'PreCompact', 'PostCompact'})
SESSION_SOURCES = frozenset({'startup', 'resume', 'clear'})
SESSION = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
                     r'(?:\.[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})?\Z', re.I)
RUN = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:@/+-]{0,127}\Z')
METER_SOURCE = 'openclaw_reported_usage'
MAX_TOKENS = 10000000


def _object(value, name):
    if type(value) is not dict:
        raise AdapterUnavailable('invalid_' + name)
    return value


def session_id(value):
    """The chat's session text as the plugin sends it (a session UUID, optionally '.' and its lifecycle revision)."""
    value = identifier(value, 'session_id', 80)
    if not SESSION.match(value):
        raise AdapterUnavailable('invalid_session_id')
    return value


def run_id(value):
    value = identifier(value, 'run_id', 128)
    if not RUN.match(value):
        raise AdapterUnavailable('invalid_run_id')
    return value


def normalise_hook(event, expected_session=None):
    """The scheduler's view of one plugin event: closed fields and numbers only."""
    _object(event, 'hook')
    session = session_id(event.get('session_id'))
    if expected_session is not None and session != expected_session:
        raise AdapterUnavailable('session_mismatch')
    name = event.get('hook_event_name')
    if name not in EVENTS:
        raise AdapterUnavailable('unsupported_event')
    marker = _object(event.get('openclaw'), 'openclaw')
    if marker.get('source') != SOURCE or marker.get('format') != 1:
        raise AdapterUnavailable('not_the_openclaw_plugin')
    out = {'contract_version': 1, 'host': 'openclaw', 'event': name, 'session_id': session,
           'host_session_key': 'openclaw:' + session, 'agent_id': 'root', 'authority': 'observation_only'}
    if marker.get('run_id') is not None:
        # One OpenClaw run per message from the person: the turn every event of that message belongs to.
        out['turn_id'] = run_id(marker['run_id'])
    if name == 'UserPromptSubmit' and event.get('priority_cue') is not None:
        # The plugin reads the message inside OpenClaw with the engine's own rules (memory_v65_priority.cue) and
        # sends one closed code; the structural cue (mid_turn) is the lifecycle's own.
        from memory_v65_priority import CUES
        if event['priority_cue'] not in CUES or event['priority_cue'] == 'mid_turn':
            raise AdapterUnavailable('unknown_priority_cue')
        out['priority_cue'] = event['priority_cue']
    if name == 'SessionStart':
        if event.get('source') not in SESSION_SOURCES:
            raise AdapterUnavailable('unsupported_session_source')
        out['source'] = event['source']
    if name in {'PreCompact', 'PostCompact'}:
        # OpenClaw names no trigger and gives plugins no veto: the plugin reports every compaction as automatic.
        if event.get('trigger') not in {'auto', 'manual'}:
            raise AdapterUnavailable('unsupported_trigger')
        out['trigger'] = event['trigger']
    if name == 'Stop':
        if event.get('stop_hook_active') is not False:
            raise AdapterUnavailable('invalid_stop_hook_active')
        out['stop_hook_active'] = False
        usage = event.get('usage')
        if type(usage) is dict:
            used, window = usage.get('used_tokens'), usage.get('window_tokens')
            if type(used) is int and 0 <= used <= MAX_TOKENS:
                out['context_tokens'] = used
                if type(window) is int and 8000 <= window <= MAX_TOKENS and used <= window:
                    out['context_window'] = window
            if isinstance(usage.get('model'), str) and 0 < len(usage['model']) <= 256:
                out['model'] = identifier(usage['model'], 'model', 256)
    if name == 'PostToolUse':
        out['tool_name'] = identifier(event.get('tool_name'), 'tool_name', 256)
        out['tool_use_id'] = identifier(event.get('tool_call_id'), 'tool_use_id', 256)
        out['tool_response_bytes'] = integer(event.get('tool_response_bytes', 0), 'tool_response_bytes', 0, 2**31)
    return out


def read_meter(event, cursor, *, now_ms):
    """How full the chat is, from the token counts OpenClaw reported for its newest reply (sent with Stop).

    Other events carry no count: they repeat the last reading, not fresh, so tool output since then still counts as
    an upper bound. The window is known only when OpenClaw resolved one for the model. Never authority, identity or
    a host qualification."""
    base = {'host': 'openclaw', 'source': METER_SOURCE, 'native_identity_verified': False,
            'native_host_qualified': False}
    previous = cursor if type(cursor) is dict else {}
    try:
        integer(now_ms, 'now_ms')
        used = event.get('context_tokens')
        if type(used) is int:
            window = event.get('context_window')
            if window is not None:
                usage_pair(used, window)
            sequence = integer(previous.get('sequence', 0), 'cursor_sequence') + 1
            sample = {'used_tokens': used, 'window_tokens': window, 'timestamp_ms': now_ms, 'sequence': sequence,
                      'model': event.get('model'), 'source': METER_SOURCE}
            return {**base, 'contract_version': ADAPTER_CONTRACT, 'available': True, 'reason': None,
                    'authority': 'observation_only', 'fresh': True, 'sample_age_ms': 0,
                    'cursor': {'sequence': sequence, 'sample': sample}, 'sample': sample}
        sample = previous.get('sample')
        if type(sample) is dict and type(sample.get('used_tokens')) is int:
            return {**base, 'contract_version': ADAPTER_CONTRACT, 'available': True, 'reason': 'no_count_in_this_event',
                    'authority': 'observation_only', 'fresh': False,
                    'sample_age_ms': max(0, now_ms - int(sample.get('timestamp_ms') or now_ms)),
                    'cursor': previous, 'sample': dict(sample)}
        return unavailable('no_usage_reported_yet', **base, sample=None, fresh=False, cursor=previous or None)
    except AdapterUnavailable as error:
        return unavailable(error.reason, **base, sample=None, fresh=False, cursor=previous or None)


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()


def fingerprint(project_root, *, plugin_version=None):
    """What the scheduler's evidence is tied to: this adapter, engine, platform and Python. The integration is the
    plugin's own hook call reaching this engine; OpenClaw's settings are not read."""
    from memory_v62 import VERSION
    components = {'contract_version': 1, 'host': 'openclaw', 'adapter_version': ADAPTER_VERSION,
                  'engine_version': VERSION,
                  'plugin_version': plugin_version if isinstance(plugin_version, str) and len(plugin_version) <= 64 else None,
                  'platform': {'system': platform.system(), 'release': platform.release(), 'machine': platform.machine()},
                  'interpreter': {'path': sys.executable, 'version': platform.python_version()}}
    integration = {'integration_observation_complete': True, 'hook_entries_present': True,
                   'selected_hook_events': sorted(EVENTS), 'effective_settings_verified': False,
                   'observation_scope': "the plugin's own hook call; OpenClaw's settings are not read"}
    from memory_v65_adapter_state import attach, observe
    return attach({'fingerprint': {'sha256': _digest(components), 'components': components}, 'integration': integration,
                   'active_versions': {'available': False, 'reason': 'openclaw_process_version_not_verified'},
                   'version_observation': {'plugin_version': components['plugin_version'], 'source': 'plugin_event'},
                   'scope': 'Read-only plugin and platform observations; no trusted identity or native qualification'},
                  observe(Path(project_root).resolve(), 'openclaw'))
