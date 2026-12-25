# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Validated consolidation limits; old receipts remain historical evidence.

New passes pin their item/batch ceilings in the begin receipt. Raising a setting
does not expand an open pass. These limits gate new work, not historical receipt
inspection/repair, follow-up or deferral; existing source/effect guards still apply.
"""

from memory_v65_features import feature_enabled
import copy
import json

LIMITS = {
    'consolidation_min_checkpoints': (3, 1, 32),
    'consolidation_max_items_per_pass': (30, 1, 128),      # 8.1.0: three calls of 10 (it was 10, so a long chat needed a pass for each call)
    'consolidation_max_batches_per_pass': (3, 1, 3),
}


def settings(control):
    raw = control.c.L.read_config_block(str(control.c.directory), 'continuity')
    out = {'explicit': sorted(set(raw) & set(LIMITS)),
           'enabled': feature_enabled(control.c, 'v65_consolidation_enabled', raw)}
    for key, (default, low, high) in LIMITS.items():
        value = raw.get(key, default)
        if type(value) is str and value.isascii() and value.isdecimal():
            digits = value.lstrip('0') or '0'
            value = int(digits) if len(digits) <= 3 else None
        control.need(type(value) is int and low <= value <= high, 'INVALID_CONSOLIDATION_CONFIG',
                     'continuity.' + key + ' must be an integer from ' + str(low) + ' through ' + str(high) + '.')
        out[key] = value
    return out


PARK_AFTER_DAYS = (7, 0, 365)


def park_cutoff(control):
    """6.6.0: notes left unsorted this many days are parked (kept, still undecided and
    reviewable) instead of blocking offers and completion. 0 switches parking off.
    Parking writes nothing: it is a read-time rule, so no disposition lacks a receipt."""
    raw = control.c.L.read_config_block(str(control.c.directory), 'continuity')
    value = raw.get('consolidation_park_after_days', PARK_AFTER_DAYS[0])
    if type(value) is str and value.isascii() and value.isdecimal() and len(value) <= 3:
        value = int(value)
    control.need(type(value) is int and PARK_AFTER_DAYS[1] <= value <= PARK_AFTER_DAYS[2], 'INVALID_CONSOLIDATION_CONFIG',
                 'continuity.consolidation_park_after_days must be an integer from 0 through 365.')
    return None if value == 0 else control.c.now() - value * 86400000


def _ts_ms(text):
    from datetime import datetime
    try:
        return int(datetime.fromisoformat(str(text).replace('Z', '+00:00')).timestamp() * 1000)
    except (TypeError, ValueError, OverflowError):
        return None


def parked(conn, item, cutoff):
    """An undecided note older than the cutoff is parked. Its age comes from its
    origin row when one is registered, otherwise from its saved checkpoint.
    8.3.0: so is a line whose checkpoint was saved with "remember" and said there already what lasts."""
    if said_already(conn, item):
        return True
    if cutoff is None:
        return False
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pm65_consolidation_items'").fetchone():
        row = conn.execute('SELECT disposition,batch_operation_id,created_ms FROM pm65_consolidation_items WHERE origin_key=?',
                           (item['origin_key'],)).fetchone()
        if row is not None:
            return row['disposition'] == 'undecided' and row['batch_operation_id'] is None and row['created_ms'] <= cutoff
    saved = conn.execute('SELECT created_ts FROM checkpoints WHERE checkpoint_id=?', (item['checkpoint_id'],)).fetchone()
    born = _ts_ms(saved[0]) if saved else None
    return born is not None and born <= cutoff


def said_already(conn, item):
    """8.3.0: a line that the call which saved it has settled itself (memory_v810_remember.settled). Read-time only."""
    row = conn.execute('SELECT payload_json FROM checkpoints WHERE checkpoint_id=?', (item['checkpoint_id'],)).fetchone()
    if row is None or type(row[0]) is not str or 'Lasting record ' not in row[0]:
        return False
    import json
    import memory_v810_remember as remember
    try:
        payload = json.loads(row[0])
    except ValueError:
        return False
    return remember.settled(payload, item['field'], item['value'])


def pin(policy):
    return {'format': 1, 'max_items_per_pass': policy['consolidation_max_items_per_pass'],
            'max_batches_per_pass': policy['consolidation_max_batches_per_pass']}


def pinned(control, conn, passed):
    row = conn.execute('''SELECT result_json,task_run_id,store_epoch FROM pm_continuity_receipts
        WHERE owner_key=? AND operation_id=? AND operation_type='consolidation_begin' ''',
        (control.f._owner(), passed['begin_operation_id'])).fetchone()
    control.need(row is not None and row['task_run_id'] == passed['task_run_id'] and
                 row['store_epoch'] == passed['store_epoch'], 'REQUEST_RECOVERY_INCOMPLETE',
                 'The exact pass policy receipt is missing.')
    data = control.v.strict_loads(row['result_json']).get('data', {})
    limits = data.get('limits')
    if limits is None:
        control.need(data.get('max_batches') == 3, 'REQUEST_RECOVERY_INCOMPLETE', 'Historical pass bound differs.')
        return {'format': 0, 'max_items_per_pass': 128, 'max_batches_per_pass': 3}
    control.need(type(limits) is dict and set(limits) == {'format', 'max_items_per_pass', 'max_batches_per_pass'} and
                 type(limits['format']) is int and limits['format'] == 1 and
                 type(limits['max_items_per_pass']) is int and 1 <= limits['max_items_per_pass'] <= 128 and
                 type(limits['max_batches_per_pass']) is int and 1 <= limits['max_batches_per_pass'] <= 3 and
                 data.get('limits_sha256') == control.v.digest(limits) and
                 data.get('max_batches') == limits['max_batches_per_pass'],
                 'REQUEST_RECOVERY_INCOMPLETE', 'Pass limits differ from the begin receipt.')
    return copy.deepcopy(limits)


def effective(control, conn, passed, *, policy=None):
    original = pinned(control, conn, passed)
    policy = settings(control) if policy is None else policy
    result = copy.deepcopy(original)
    for name in ('max_items_per_pass', 'max_batches_per_pass'):
        key = 'consolidation_' + name
        # Old passes had fixed 128/3 bounds. Merely installing a new runtime does
        # not reinterpret them as newly opened default-ten passes.
        if original['format'] or key in policy['explicit']:
            result[name] = min(original[name], policy[key])
    return result


def admit(control, conn, passed, *, batch_no, policy=None):
    limits = effective(control, conn, passed, policy=policy)
    origins = json.loads(passed['origins_json'])
    control.need(len(origins) <= limits['max_items_per_pass'] and batch_no <= limits['max_batches_per_pass'],
                 'CONSOLIDATION_PASS_LIMIT', 'This pass exceeds its pinned or current limits; preserve it and defer before a fresh pass.')
    return limits
