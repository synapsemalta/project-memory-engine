# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Bounded consolidation offers during captured Codex turns, never source writes.

The command adapter supplies event provenance; the SDK capture receipt supplies
the matching native turn. Neither an offer nor a checkpoint integrity check is
semantic approval. The same host AI must use the existing guarded controls.
"""
import copy
import uuid
from memory_v65_capabilities import command_origin
from memory_v65_consolidation_store import enabled, prepare, inspect_item, OWNER_FIELDS

COOLDOWN_MS = 60000


# 8.0.1: why a pass is offered, in words (the offer's text).
WHY = {'request_work_finished': 'the request\'s work is finished', 'three_verified_checkpoints': 'three checkpoints wait',
       'configured_checkpoint_threshold': 'enough checkpoints wait', 'post_recovery_anchor': 'after a recovery'}


def _earlier_notes(control):
    """How many grouped notes of earlier chats wait (the background chores' own report; a count, never text)."""
    import json
    try:
        path = control.c.directory / 'runtime' / 'background' / 'status.json'
        if path.stat().st_size > 262144:
            return 0
        count = (json.loads(path.read_text(encoding='utf-8')).get('earlier_notes') or {}).get('notes_waiting')
        return count if type(count) is int and 0 < count < 10 ** 7 else 0
    except (OSError, ValueError, AttributeError):
        return 0


def _basis(control, ref, event):
    """Inspect the real persisted capture without inventing an SDK context."""
    c, v, r = control.c, control.v, control.r
    native = {'thread_id': event['session_id'], 'turn_id': event['turn_id']}
    with c.connection(maintenance=True) as conn:
        task = control._task(conn, mutable=True)
        if task['status'] != 'active' or task['baseline_required'] or control._inspect_notices(conn):
            return None
        bindings = control._bindings(conn)
        selected = [b for b in bindings if b['selected'] and b['binding_state'] == 'active']
        if len(selected) != 1:
            return None
        _, payload = c._head(conn, 'task', selected[0]['active_request_id'])
        request = payload['content']['request']
        if control._ref(selected[0], payload, task['input_revision']) != ref or request['lifecycle'] != 'active':
            return None
        matches = []
        rows = conn.execute('''SELECT receipt_id,result_json,validation_manifest_json FROM pm_commits
            WHERE owner_key=? AND task_run_id=? AND store_epoch=? AND operation_type='request_capture'
            ORDER BY committed_at_ms DESC LIMIT 65''',
            (control.f._owner(), r['task_run_id'], r['store_epoch']))
        for row in rows:
            c.remaining()
            result = v.strict_loads(row['result_json'])
            validation = v.strict_loads(row['validation_manifest_json'])
            if (result.get('binding_revision') == ref['binding_revision'] and
                    result.get('input_revision') == ref['input_revision'] and
                    result.get('selected_request_id') == ref['id'] and result.get('event_ids') and
                    validation.get('owner') == control.f._owner() and
                    validation.get('project_id') == r['project_id'] and
                    validation.get('native_capture_identity') == native):
                matches.append(row['receipt_id'])
        if len(matches) != 1:
            return None
        return {'capture_receipt_id': matches[0], 'active_request_ref': copy.deepcopy(ref),
                'context_generation': task['context_generation'],
                'no_remaining_stages': request.get('progress', {}).get('remaining_stages') == []}


def _undecided(control, conn, minimum):
    """Bounded exact readbacks prove the configured trigger, not all work."""
    c, v, r = control.c, control.v, control.r
    from memory_v65_consolidation_config import park_cutoff, parked
    cutoff = park_cutoff(control)
    rows = conn.execute('''SELECT h.checkpoint_id,h.payload_sha256,h.verification_basis
        FROM pm65_consolidation_checkpoints h
        WHERE h.project_id=? AND h.store_epoch=? AND h.task_run_id=? AND h.host_session_key=? AND h.agent_id=?
        AND h.context_generation<=? AND EXISTS (
            SELECT 1 FROM pm65_consolidation_items i
            LEFT JOIN pm65_consolidation_lineage l ON l.origin_key=i.origin_key
            WHERE i.checkpoint_id=h.checkpoint_id AND i.category='candidate' AND i.batch_operation_id IS NULL
            AND ((i.disposition='undecided' AND i.created_ms>?) OR (i.disposition='superseded' AND l.origin_key IS NOT NULL)))
        ORDER BY h.checkpoint_id LIMIT ?''',
        tuple(r[k] for k in OWNER_FIELDS) + (r['context_generation'], -1 if cutoff is None else cutoff, minimum)).fetchall()
    result = []
    for row in rows:
        c.remaining()
        control.need(row['verification_basis'] == 'exact_checkpoint_integrity_readback',
                     'REQUEST_RECOVERY_INCOMPLETE', 'Consolidation verification basis changed.')
        saved = prepare(control, row['checkpoint_id'], row['payload_sha256'])
        for item in saved['origin']['items']:
            c.remaining()
            status = inspect_item(control, conn, item)
            control.need(status is not None, 'REQUEST_RECOVERY_INCOMPLETE', 'Verified origin ledger is incomplete.')
            if status.get('consolidation_state') == 'undecided' and not parked(conn, item, cutoff):
                result.append({'checkpoint_id': row['checkpoint_id'], 'payload_sha256': row['payload_sha256']})
                break
    return result


def _anchor(control, conn, state, ref):
    r, v = control.r, control.v
    anchor = state.get('post_recovery_anchor') or {}
    cp = anchor.get('checkpoint_id') if (anchor.get('state') == 'verified' and
        anchor.get('context_generation') == r['context_generation'] and anchor.get('active_request_ref') == ref) else None
    sql = '''SELECT h.checkpoint_id,h.payload_sha256 FROM pm65_consolidation_checkpoints h
        JOIN checkpoints p ON p.checkpoint_id=h.checkpoint_id
        WHERE h.project_id=? AND h.store_epoch=? AND h.task_run_id=? AND h.host_session_key=? AND h.agent_id=?
        AND h.context_generation=? AND h.active_request_json=? AND '''
    args = tuple(r[k] for k in OWNER_FIELDS) + (r['context_generation'], v.canonical(ref))
    if cp:
        sql += 'h.checkpoint_id=?'; args += (cp,)
    else:
        sql += "p.trigger='post_recovery_anchor' ORDER BY p.created_ts DESC,h.checkpoint_id DESC LIMIT 1"
    row = conn.execute(sql, args).fetchone()
    if not row:
        return None
    prepare(control, row['checkpoint_id'], row['payload_sha256'])
    return row['checkpoint_id']


def consider(control, conn, task, ref, state, event, *, checkpoint_busy):
    """Called under existing owner/task locks, in the hook's working transaction.

    Record at most one offer per native turn and generation, with a one-minute
    cooldown across offers. Delivery is best effort: a recorded offer does not
    prove the AI saw it. Status/queue and explicit consolidation remain available.
    """
    c, v, r = control.c, control.v, control.r
    def quiet(reason):
        return {'offered': False, 'reason': reason}, None
    if not enabled(control):
        return quiet('disabled')
    from memory_v65_consolidation_config import settings
    policy=settings(control)
    if event['event'] not in {'UserPromptSubmit', 'PostToolUse'}:
        return quiet('outside_active_turn')
    if not event.get('turn_id') or not command_origin(control, event):
        return quiet('native_hook_identity_unavailable')
    turn = event['turn_id']
    if turn in state.get('continued_turns', []) or turn in state.get('interrupted_turns', []):
        return quiet('continuation_or_interrupted_turn')
    if checkpoint_busy or state.get('last_readback_error'):
        return quiet('checkpoint_first')
    if not ref or task['baseline_required'] or task['status'] != 'active' or state.get('episode_pending'):
        return quiet('capture_or_recovery_required')
    key = v.digest([r['host_session_key'], turn, task['context_generation']])
    last = state.get('consolidation_last_offer') or {}
    if last.get('turn_generation_key') == key:
        return quiet('already_offered_this_turn')
    if last and c.now() - last['offered_ms'] < COOLDOWN_MS:
        return quiet('cooldown')
    basis = _basis(control, ref, event)
    if basis is None:
        return quiet('current_turn_capture_required')
    passed = conn.execute('''SELECT 1 FROM pm65_consolidation_passes
        WHERE project_id=? AND store_epoch=? AND task_id=? AND state='open' LIMIT 1''',
        (r['project_id'], r['store_epoch'], task['task_id'])).fetchone()
    if passed:
        return quiet('pass_already_open')
    pending = _undecided(control, conn, policy['consolidation_min_checkpoints'])
    if not pending:
        return quiet('no_verified_undecided_items')
    anchor = _anchor(control, conn, state, ref)
    reason = ('request_work_finished' if basis['no_remaining_stages'] else
              'three_verified_checkpoints' if len(pending) >= policy['consolidation_min_checkpoints'] and policy['consolidation_min_checkpoints']==3 else
              'configured_checkpoint_threshold' if len(pending) >= policy['consolidation_min_checkpoints'] else
              'post_recovery_anchor' if anchor else None)
    if reason is None:
        return quiet('below_trigger')
    c.fault('pm65_consolidation_offer_checked', task_run_id=r['task_run_id'])
    if not enabled(control) or settings(control)!=policy or _basis(control, ref, event) != basis:
        return quiet('capture_or_policy_changed')
    offer_id = 'CNSO-' + str(uuid.uuid5(uuid.NAMESPACE_URL, v.canonical([
        r['project_id'], r['store_epoch'], r['task_run_id'], key])))
    # 8.0.1: the offer says what to do in plain words, promoting first, with one call that can be copied. Until
    # 8.0.0 it named no call that saves a note, and passes kept or dropped every note.
    message = ('PROJECT MEMORY CONSOLIDATION OFFER ' + offer_id + '\n'
        'Tidy-up pass: checkpoint notes of this task wait to be sorted (' + WHY[reason] + '). Same working AI: '
        'decide each note yourself. Save what lasts, propose what should be a rule, drop the rest.\n'
        '- promote: a fact or result that still matters next month (kind step), something still to do (task), a '
        'file worth knowing (artifact).\n'
        '- propose: what the person said as a standing instruction or decided (kind constraint or decision). It '
        'waits for the person in Review; never accept it yourself.\n'
        '- kept_provisional, superseded, rejected: routine progress, repeats, memory bookkeeping.\n'
        'Calls (task_run_id ' + r['task_run_id'] + ', context_generation ' + str(task['context_generation']) +
        ', newest active_request_ref, now ' + v.canonical(ref) + '): memory_consolidation_queue; memory_task_lease '
        'claim, then prepare again; memory_consolidation_begin with the notes; memory_consolidation_disposition, e.g. '
        '{"items": [{"checkpoint_id": "<CP-...>", "payload_sha256": "<hash>", "origin_key": "<key>", '
        '"expected_revision": 0, "disposition": "promote", "reason": "<why>", "promote": {"kind": "step", '
        '"summary": "<the fact>"}}]}; memory_consolidation_end (done). At most ' +
        str(policy['consolidation_max_items_per_pass']) + ' notes a pass, 10 a call, ' +
        str(policy['consolidation_max_batches_per_pass']) + ' call(s) that save; a call that saves returns the '
        'new active_request_ref. After an interruption send the same call again with the same operation_id; never '
        'repeat a saved effect with a new one. If the notes cannot be judged now, end the pass as deferred. This '
        'offer grants no write permission or human confirmation and authorizes no external action. One pass, then stop.')
    # 8.0.1: notes of earlier chats that never became memory wait in a project-wide list; say so when there is room.
    earlier = _earlier_notes(control)
    if earlier:
        more = (' Also: ' + format(earlier, ',') + ' earlier note(s) of this project wait; when this pass is done, take a few '
                '(memory_consolidation_queue with "source": "history").')
        if len((message + more).encode()) <= 2000:
            message += more
    control.need(len(message.encode()) <= 2000, 'CONTEXT_INCOMPLETE', 'Consolidation instruction exceeds hook budget.')
    state['consolidation_last_offer'] = {'offer_id': offer_id, 'turn_generation_key': key,
        'offered_ms': c.now(), 'context_generation': task['context_generation'],
        'capture_receipt_id': basis['capture_receipt_id'], 'trigger_reason': reason,
        'verified_pending_checkpoints_lower_bound': len(pending), 'anchor_id': anchor,
        'configured_limits': {key: value for key, value in policy.items() if key not in {'explicit','enabled'}},
        'model_visible_delivery_verified': False}
    return {'offered': True, **copy.deepcopy(state['consolidation_last_offer'])}, message
