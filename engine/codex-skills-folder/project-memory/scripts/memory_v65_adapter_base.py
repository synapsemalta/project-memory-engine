# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Versioned, JSON-only adapter contracts. Observations grant no write authority."""
from __future__ import annotations

ADAPTER_CONTRACT = 1
CAPABILITIES = ('meter', 'hook_execution', 'model_visible_delivery', 'mcp_connection',
                'native_identity', 'checkpoint_readback', 'recovery')
STATES = ('unknown', 'unverified', 'reverify_required', 'verified_in_use',
          'qualified', 'degraded', 'unavailable')


class AdapterUnavailable(ValueError):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def identifier(value, field, maximum=128):
    if (not isinstance(value, str) or not value or len(value) > maximum
            or any(ord(char) < 32 for char in value)):
        raise AdapterUnavailable('invalid_' + field)
    return value


def integer(value, field, low=0, high=2**53):
    if type(value) is not int or not low <= value <= high:
        raise AdapterUnavailable('invalid_' + field)
    return value


def usage_pair(used, window):
    integer(window, 'window', 8000, 10000000)
    integer(used, 'used', 0, window)
    return used, window


def capacity_baseline(sample, previous=None):
    """Retain the last explained model/window pair even when usage is invalid.

    A different window requires two known, distinct model IDs. A missing model,
    compaction, failed sample or repeated read cannot explain a capacity jump.
    This is numeric sanity, never evidence of host identity or qualification.
    """
    if previous is not None:
        if type(previous) is not dict or set(previous)!={'window_tokens','model'}:
            raise AdapterUnavailable('invalid_capacity_baseline')
        usage_pair(0,previous['window_tokens'])
        if previous['model'] is not None:identifier(previous['model'],'model',256)
        previous=dict(previous)
    if sample is None:return previous
    usage_pair(0,sample.get('window_tokens'))
    model=sample.get('model')
    if model is not None:identifier(model,'model',256)
    window=sample['window_tokens']
    if previous and window!=previous['window_tokens']:
        if model is None or previous['model'] is None or model==previous['model']:
            raise AdapterUnavailable('window_changed_without_model_change')
    return {'window_tokens':window,'model':model if model is not None else previous['model'] if previous else None}


def unavailable(reason, **details):
    return {'contract_version': ADAPTER_CONTRACT, 'available': False,
            'reason': reason, 'authority': 'observation_only', **details}
