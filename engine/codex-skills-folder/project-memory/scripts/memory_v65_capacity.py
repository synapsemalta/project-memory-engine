# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Capacity policy from explicitly observed numeric limits; never a tokenizer."""
from __future__ import annotations
from pathlib import Path
import os
import stat
from memory_v65_adapter_base import AdapterUnavailable, integer, usage_pair, unavailable


def read_codex_config(path):
    try:
        import memory_v65_toml as tomllib
    except ImportError:
        return {'available': False, 'reason': 'toml_parser_unavailable', 'limits': {}}
    try:
        path = Path(path)
        fd=os.open(path,os.O_RDONLY|getattr(os,'O_NONBLOCK',0))
        with os.fdopen(fd,'rb') as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return {'available':False,'reason':'config_not_regular','limits':{}}
            raw=stream.read(1048577)
        if len(raw) > 1048576:
            return {'available': False, 'reason': 'config_too_large', 'limits': {}}
        value = tomllib.loads(raw.decode('utf-8'))
        keys = ('model_auto_compact_token_limit', 'model_auto_compact_token_limit_scope',
                'model_context_window', 'model')
        return {'available': True, 'limits': {key: value[key] for key in keys if key in value},
                'source': 'observed_config_file_not_effective_runtime'}
    except (OSError, ValueError):
        return {'available': False, 'reason': 'config_unavailable_or_invalid', 'limits': {}}


def _context_capacity(candidates):
    """6.7.1: the chat's real room (window and compaction limits). The person's
    checkpoint_capacity_tokens only sets how often checkpoints are asked for; it never
    shrinks the recovery allowance or optional context sizing (in model tests a 50,000
    setting gave RECOVERY_BUDGET_EXCEEDED and CONTEXT_INCOMPLETE in a 258,000-token chat)."""
    real = [item['tokens'] for item in candidates if item.get('source') != 'explicit_checkpoint_capacity_cap']
    return min(real) if real else None


def resolve_capacity(window_tokens, *, configured_limit=None, limit_scope='total',
                     prefix_tokens=None, learned_auto_floor=None, user_cap=None,
                     divisor=5, minimum_interval=8000):
    try:
        usage_pair(0, window_tokens)
        integer(divisor, 'divisor', 3, 10)
        integer(minimum_interval, 'minimum_interval', 1, 10000000)
    except AdapterUnavailable as error:
        return unavailable(error.reason)
    candidates = [{'tokens': window_tokens, 'source': 'observed_model_window'}]
    unavailable_inputs = []
    if configured_limit is not None:
        if type(configured_limit) is not int or configured_limit <= 0:
            unavailable_inputs.append('invalid_configured_limit')
        elif limit_scope == 'total':
            candidates.append({'tokens': configured_limit, 'source': 'configured_total_limit'})
        elif limit_scope == 'body_after_prefix':
            if type(prefix_tokens) is int and 0 <= prefix_tokens <= window_tokens:
                candidates.append({'tokens': prefix_tokens+configured_limit,
                                   'source': 'configured_body_limit_with_observed_prefix'})
            else:
                unavailable_inputs.append('body_prefix_unknown')
        else:
            unavailable_inputs.append('unknown_limit_scope')
    for value, source in ((learned_auto_floor, 'confirmed_auto_compaction_floor'),
                          (user_cap, 'explicit_checkpoint_capacity_cap')):
        if value is not None:
            if type(value) is int and value > 0:
                candidates.append({'tokens': value, 'source': source})
            else:
                unavailable_inputs.append('invalid_'+source)
    capacity = min(item['tokens'] for item in candidates)
    interval = max(minimum_interval, capacity // divisor)
    return {'available': True, 'authority': 'observation_only',
            'effective_capacity_tokens': capacity, 'window_tokens': window_tokens,
            'context_capacity_tokens': _context_capacity(candidates),
            'interval_tokens': interval, 'divisor': divisor, 'inputs': candidates,
            'unavailable_inputs': unavailable_inputs,
            'interval_reaches_capacity': interval >= capacity,
            'compaction_prediction_guaranteed': False}


UNKNOWN_WINDOW_STEP_BASIS = 200000


def resolve_claude_capacity(window_tokens, *, compaction_floor=None, user_cap=None, divisor=5,
                            minimum_interval=8000):
    """7.3.0: a Claude Code chat's room.

    The status line reports the window. The desktop app runs no status line, so its
    window is learned at the chat's first auto compaction (the most it held before Claude
    Code compacted it) and is unknown until then: no room is reported (no percentage),
    and checkpoints are asked for every fifth of a 200,000-token window, never guessed
    from a model name.
    """
    if window_tokens is not None:
        return resolve_capacity(window_tokens, learned_auto_floor=compaction_floor, user_cap=user_cap,
                                divisor=divisor, minimum_interval=minimum_interval)
    if compaction_floor is not None:
        result = resolve_capacity(compaction_floor, user_cap=user_cap, divisor=divisor,
                                  minimum_interval=minimum_interval)
        if result.get('available'):
            result['inputs'][0]['source'] = 'confirmed_auto_compaction_floor'
            result['window_tokens'] = None
        return result
    try:
        integer(divisor, 'divisor', 3, 10)
        integer(minimum_interval, 'minimum_interval', 1, 10000000)
    except AdapterUnavailable as error:
        return unavailable(error.reason)
    basis = user_cap if type(user_cap) is int and user_cap > 0 else UNKNOWN_WINDOW_STEP_BASIS
    return {'available': True, 'authority': 'observation_only', 'window_known': False,
            'effective_capacity_tokens': None, 'window_tokens': None, 'context_capacity_tokens': None,
            'interval_tokens': max(minimum_interval, basis // divisor), 'divisor': divisor,
            'inputs': [{'tokens': basis, 'source': 'explicit_checkpoint_capacity_cap' if basis == user_cap
                        else 'step_basis_window_unknown'}],
            'unavailable_inputs': ['window_unknown'], 'interval_reaches_capacity': False,
            'compaction_prediction_guaranteed': False}


def resolve_codex_capacity(window_tokens, observations, *, prefix_tokens=None,
                           user_cap=None, learned_auto_floor=None, divisor=5,
                           minimum_interval=8000):
    """Combine bounded config observations without treating files as host policy.

    Every usable limit may only reduce the observed window. An unknown prefix
    never turns a body-only limit into a guessed total-context limit.
    """
    result = resolve_capacity(window_tokens, user_cap=user_cap,
        learned_auto_floor=learned_auto_floor, divisor=divisor,
        minimum_interval=minimum_interval)
    if not result.get('available'):
        return result
    for index, observation in enumerate(observations):
        if not observation.get('available'):
            result['unavailable_inputs'].append('config_'+str(index)+':unavailable')
            continue
        limits = observation.get('limits', {})
        item = resolve_capacity(window_tokens,
            configured_limit=limits.get('model_auto_compact_token_limit'),
            limit_scope=limits.get('model_auto_compact_token_limit_scope', 'total'),
            prefix_tokens=prefix_tokens, divisor=divisor, minimum_interval=minimum_interval)
        for candidate in item['inputs'][1:]:
            result['inputs'].append(dict(candidate, config_observation=index,
                quality='file_observation_not_effective_runtime_attestation'))
        result['unavailable_inputs'].extend('config_'+str(index)+':'+reason
                                          for reason in item['unavailable_inputs'])
    capacity = min(candidate['tokens'] for candidate in result['inputs'])
    interval = max(minimum_interval, capacity // divisor)
    result.update(effective_capacity_tokens=capacity, interval_tokens=interval,
                  context_capacity_tokens=_context_capacity(result['inputs']),
                  interval_reaches_capacity=interval >= capacity)
    return result
