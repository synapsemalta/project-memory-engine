# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Current-request binding without a claim of human or unseen-queue confirmation.

Only the MCP adapter supplies the live RequestContext. A capture receipt anchors
the request revision to that native chat/turn. Normal host authorization still
governs the tool call; this observer does not grant external-action permission.
"""
import copy
import hashlib
import json
from pathlib import Path


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def coverage_basis(challenge, identity):
    require(challenge['host_session_key'] == 'codex:' + identity['thread_id'],
            'Current request belongs to another native chat.')
    capture = challenge.get('native_capture')
    require(type(capture) is dict and capture.get('native_identity') == identity,
            'Capture the current instruction through this native chat before saving; no form was requested.')
    require(capture.get('input_revision') == challenge['input_revision'] and
            capture.get('binding_revision') == challenge['binding_revision'] and
            capture.get('selected_request_id') == challenge['selected_request_ref']['id'],
            'The native capture no longer covers the selected request and input revision.')
    keys = ('project_id', 'store_epoch', 'host_session_key', 'agent_id', 'task_run_id',
            'worktree_id', 'context_generation', 'input_revision', 'binding_revision',
            'selected_request_ref', 'snapshot_sha256', 'invocation_nonce')
    return {'format': 1, 'mode': 'mcp_current_request', 'native_identity': copy.deepcopy(identity),
            'basis': {k: copy.deepcopy(challenge[k]) for k in keys},
            'saved_request_sha256': digest(challenge['saved_request']),
            'native_capture': copy.deepcopy(capture),
            'coverage': 'captured_current_request_only_unseen_queue_unverified'}


def validate_coverage(coverage, challenge):
    require(type(coverage) is dict, 'Missing current-request observation.')
    identity = coverage.get('native_identity')
    require(type(identity) is dict and set(identity) == {'thread_id', 'turn_id'} and
            all(isinstance(v, str) and 0 < len(v) <= 200 for v in identity.values()),
            'Invalid native identity.')
    require(canonical(coverage) == canonical(coverage_basis(challenge, identity)),
            'Current-request observation changed binding, scope, capture or invocation.')
    return digest(coverage)


def registration(context):
    from memory_v621_mcp_input import host_identity
    identity = host_identity(context.meta)
    session = context.session
    state = None

    def observe(challenge):
        nonlocal state
        require(host_identity(context.meta) == identity and context.session is session,
                'Native request channel changed.')
        coverage = coverage_basis(challenge, identity)
        revision = validate_coverage(coverage, challenge)
        if challenge['phase'] == 'initial':
            require(state is None, 'Current-request observation cannot be replayed.')
            state = revision
        else:
            require(challenge['phase'] == 'final' and state == revision,
                    'Current-request observation is stale.')
        return {'challenge_sha256': digest(challenge), 'current_input_confirmed': False,
                'current_request_bound': True, 'coverage_revision': revision, 'host_coverage': coverage}

    return {'adapter_id': 'codex-current-request-v1',
            'source_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'coverage': 'mcp_current_request', 'attest': observe}
