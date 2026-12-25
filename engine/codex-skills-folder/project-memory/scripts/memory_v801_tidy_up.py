# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.0.1: a tidy-up pass saves what lasts, in the disposition call itself.

Until 8.0.0 the disposition call could only keep or drop a checkpoint note. Making a note a lasting record was a
route of its own (an anchor checkpoint, a planned batch, an action reservation, a fresh preparation, a guarded save
and a read-back), and that route only took records under an output the captured request had declared, with that
output's content conditions. Passes sorted thousands of notes and saved almost none of them.

From 8.0.1 a note's disposition may also be "promote" (a step, a task or an artifact: saved as a lasting record) or
"propose" (a decision or a rule: saved as proposed, so it waits for the person and applies only after they accept
it; nothing here can accept). The engine then makes the calls of that same route itself, one after the other,
through the public operations and with this chat's own identity (memory_v62_checkpoint.inner_call), so every check
of every call runs as if the chat had made it and every step leaves its usual receipt. Nothing here writes a store.

The records of a pass go under one output of their own, TIDY_OUTPUT, which a request need not declare: they are
memory upkeep, not something the request asked to be delivered. Only the planned batch of an open pass can use it, and
(8.1.0) the save a checkpoint call makes for its "remember" (reserved_for_batch), and only to create the five kinds
named above.

Every step has an operation ID made from the calling operation's ID, so the same call sent again finishes what an
interrupted one began and makes nothing twice (run() first looks for the batch and the anchor it made before).
"""
import contextlib
import copy
import json
import re
import uuid
from datetime import datetime, timezone

TIDY_OUTPUT = 'memory-tidy-up'
PROMOTE_KINDS = ('step', 'task', 'artifact')
PROPOSE_KINDS = ('decision', 'constraint')
SAVING = ('promote', 'propose')
ITEM_EXTRA = frozenset({'promote', 'propose', 'origins'})
SPEC_FIELDS = {'step': {'kind', 'summary', 'id', 'details'}, 'task': {'kind', 'summary', 'id', 'next_action'},
               'artifact': {'kind', 'summary', 'id', 'path'},
               'decision': {'kind', 'summary', 'id', 'body', 'rationale'},
               'constraint': {'kind', 'summary', 'id', 'body', 'rationale'}}
TEXT_LIMITS = {'summary': 500, 'details': 4000, 'body': 4000, 'rationale': 2000, 'next_action': 1000, 'path': 1024}
PREFIX = {'step': 'STEP', 'task': 'TASK', 'artifact': 'ART', 'decision': 'DEC', 'constraint': 'CON'}
MAX_GROUPED = 31                      # other notes that say the same, on one promote or propose
# How many proposed decisions and rules may wait for the person in one project (continuity.review_proposals_max).
# Past it a propose is not saved: its note stays in the queue and the reply says to wait.
PROPOSALS_MAX = (20, 1, 200)
OWNER = ('project_id', 'store_epoch', 'task_run_id', 'host_session_key', 'agent_id')
SHAPE = {
    'promote': '"promote" is {"kind": "step" | "task" | "artifact", "summary": "<what to remember>"} (an artifact also '
               'takes "path", a step "details", a task "next_action"; "id" is optional). Nothing was saved.',
    'propose': '"propose" is {"kind": "decision" | "constraint", "summary": "<the decision or rule>"} ("body", '
               '"rationale" and "id" are optional). It is saved as proposed and waits for the person. Nothing was saved.',
}


# ---------------------------------------------------------------------------------------------- the request's shape

def _plain_text(control, value, field):
    control.need(isinstance(value, str) and bool(value.strip()) and len(value) <= TEXT_LIMITS[field.rsplit('.', 1)[-1]] and
                 not any(ord(ch) < 32 and ch not in '\n\t' for ch in value), 'VALIDATION_ERROR',
                 field + ' must be a text of 1 to ' + str(TEXT_LIMITS[field.rsplit('.', 1)[-1]]) + ' characters. Nothing was saved.')


def check_item(control, item):
    """One disposition item that promotes or proposes: its shape only (the disposition call's validate)."""
    mode = item['disposition']
    spec = item.get(mode)
    kinds = PROMOTE_KINDS if mode == 'promote' else PROPOSE_KINDS
    control.need(type(spec) is dict and ('propose' if mode == 'promote' else 'promote') not in item and
                 type(spec.get('kind')) is str and spec['kind'] in kinds and not (set(spec) - SPEC_FIELDS[spec['kind']]),
                 'VALIDATION_ERROR', SHAPE[mode])
    _plain_text(control, spec.get('summary'), mode + '.summary')
    for name in ('details', 'body', 'rationale', 'next_action', 'path'):
        if name in spec:
            _plain_text(control, spec[name], mode + '.' + name)
    control.need(spec['kind'] != 'artifact' or ('path' in spec and not spec['path'].startswith(('/', '\\', '~')) and
                                                ':' not in spec['path'] and '..' not in re.split(r'[\\/]', spec['path'])),
                 'VALIDATION_ERROR', 'An artifact names its file: "path", relative to the project folder. Nothing was saved.')
    if 'id' in spec:
        control.need(type(spec['id']) is str and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,95}', spec['id']) and
                     not spec['id'].startswith('REQ-'), 'VALIDATION_ERROR',
                     mode + '.id must be 1 to 96 letters, digits, dots, dashes or underscores. Nothing was saved.')
    extra = item.get('origins', [])
    control.need(type(extra) is list and len(extra) <= MAX_GROUPED and len(set(map(str, extra))) == len(extra) and
                 all(type(key) is str and re.fullmatch('[0-9a-f]{64}', key) for key in extra) and
                 item['origin_key'] not in extra, 'VALIDATION_ERROR',
                 '"origins" lists the origin_key of other notes in this pass that say the same (at most ' +
                 str(MAX_GROUPED) + ', each once, without this item\'s own). Nothing was saved.')


def proposals_max(control):
    raw = control.c.L.read_config_block(str(control.c.directory), 'continuity')
    value = raw.get('review_proposals_max', PROPOSALS_MAX[0])
    if type(value) is str and value.isascii() and value.isdecimal() and len(value) <= 3:
        value = int(value)
    control.need(type(value) is int and PROPOSALS_MAX[1] <= value <= PROPOSALS_MAX[2], 'INVALID_CONSOLIDATION_CONFIG',
                 'continuity.review_proposals_max must be an integer from ' + str(PROPOSALS_MAX[1]) + ' through ' +
                 str(PROPOSALS_MAX[2]) + '.')
    return value


def proposals_allowed(block):
    """8.3.0: the same limit for a reader that must not refuse: a setting that is not one stands for the usual 20."""
    raw = (block or {}).get('review_proposals_max') if isinstance(block, dict) else None
    if type(raw) is str and raw.isascii() and raw.isdecimal() and len(raw) <= 3:
        raw = int(raw)
    return raw if type(raw) is int and PROPOSALS_MAX[1] <= raw <= PROPOSALS_MAX[2] else PROPOSALS_MAX[0]


def proposals_waiting(conn):
    """Proposed decisions and rules that wait for the person in this project (the durable store)."""
    return conn.execute("SELECT COUNT(*) FROM pm_records WHERE kind IN ('decision','constraint') AND status='proposed' "
                        'AND deleted_at_ms IS NULL').fetchone()[0]


def deleted_by_the_person(control, spec):
    """8.1.0: the memory with exactly these words that the person deleted (its kind and id), or None. What they deleted is
    their decision: no pass and no "remember" saves the same words again. Erased words no longer match anything."""
    c, v = control.c, control.v
    summary = spec['summary'].strip()
    with c.connection(maintenance=True) as conn:
        rows = conn.execute('SELECT r.kind, r.record_id, v.payload_json FROM pm_records r JOIN pm_versions v ON v.kind=r.kind AND '
                            "v.record_id=r.record_id AND v.version=r.current_version WHERE r.status='deleted' AND instr(v.payload_json, ?)>0",
                            (json.dumps(summary, ensure_ascii=False)[1:-1],)).fetchall()
    for row in rows:
        payload = v.strict_loads(row['payload_json'])
        content = payload.get('content') or {}
        if str(content.get('summary') or content.get('description') or '').strip() == summary and \
                ((payload.get('provenance') or {}).get('review') or {}).get('method') == 'control_panel':
            return {'kind': row['kind'], 'id': row['record_id']}
    return None


# ------------------------------------------------------------------------- the reserved output (existing guards ask)

def uses_tidy_output(outputs):
    return TIDY_OUTPUT in set(outputs or ())


def undeclared_outputs(outputs, declared):
    """The outputs a request would have had to declare: every one but the pass's own."""
    return set(outputs) - set(declared) - {TIDY_OUTPUT}


def check_plan_items(control, request):
    """consolidation_plan: what may be saved under the pass's own output. Creations only, of the five kinds, and a
    decision or rule only as proposed (its default); the save's own validators still check each record."""
    targets = {(ref.get('kind'), ref.get('id')) for ref in (request.get('output_records') or {}).get(TIDY_OUTPUT, [])
               if type(ref) is dict}
    for item in request.get('items') or []:
        if type(item) is not dict or (item.get('kind'), item.get('id')) not in targets:
            continue
        fine = (item.get('action') == 'create' and item.get('kind') in PROMOTE_KINDS + PROPOSE_KINDS and
                not item.get('supersedes'))
        if fine and item['kind'] in PROPOSE_KINDS:
            fine = item.get('status', 'proposed') == 'proposed'
        control.need(fine, 'VALIDATION_ERROR', 'The output ' + TIDY_OUTPUT + ' takes new steps, tasks and artifacts, and '
                     'decisions and rules as proposed. Anything else goes under an output the request declared.')


def reserved_for_batch(control, action):
    """request_plan_action: an action that names the pass's own output must be the very action a planned batch of
    this task's open pass asks for. Read outside any durable transaction (the action control's preparation)."""
    if not uses_tidy_output(action.get('output_refs')):
        return False
    from memory_v810_remember import reserved
    if reserved(control, action):
        return True                   # 8.1.0: the save a checkpoint's "remember" is making right now
    c, v, r = control.c, control.v, control.r
    with c.connection(plane='continuity', maintenance=True) as conn:
        c._assert_continuity(conn)
        row = None
        if v.table_exists(conn, 'pm65_consolidation_batches'):
            row = conn.execute("SELECT b.descriptor_json,p.state AS pass_state,p.project_id,p.store_epoch,p.task_run_id,"
                               "p.host_session_key,p.agent_id FROM pm65_consolidation_batches b JOIN pm65_consolidation_passes p "
                               "ON p.pass_id=b.pass_id WHERE b.operation_id=? AND b.state IN ('planned','reserved')",
                               (action.get('original_operation_id'),)).fetchone()
    control.need(row is not None and row['pass_state'] == 'open' and all(row[k] == r[k] for k in OWNER) and
                 v.strict_loads(row['descriptor_json']).get('action_template') == action and
                 action.get('action_type') == 'source_operation' and list(action.get('output_refs')) == [TIDY_OUTPUT],
                 'COMPLETION_EVIDENCE_INCOMPLETE', 'The output ' + TIDY_OUTPUT + ' belongs to tidy-up passes: only the '
                 'planned batch of this task\'s open pass can reserve it. Use an output the request declared.')
    return True


def blocked_vectors_allowed(action):
    """A record a pass saved follows the project's own search setting: with search vectors switched off, its vector
    job stays blocked and that is not a failure. (Other saves say so with a receipt_complete condition of their
    request; a pass has no request condition of its own.)"""
    return list(action.get('output_refs') or ()) == [TIDY_OUTPUT]


# ------------------------------------------------------------------------------------------------- what a pass did

def _counts(rows):
    out = {'promoted': 0, 'proposed': 0, 'kept': 0, 'dropped': 0, 'left': 0, 'records': 0}
    records = set()
    for row in rows:
        state = row['disposition']
        refs = json.loads(row['record_refs_json']) if row['record_refs_json'] else []
        if state in ('promoted', 'read_back') or (state == 'superseded' and refs):
            kinds = {ref.get('kind') for ref in refs}
            out['proposed' if kinds and kinds <= set(PROPOSE_KINDS) else 'promoted'] += 1
            records.update((ref.get('kind'), ref.get('id')) for ref in refs)
        elif state == 'kept_provisional':
            out['kept'] += 1
        elif state in ('rejected', 'superseded'):
            out['dropped'] += 1
        else:
            out['left'] += 1          # undecided, in conflict, or planned and not saved
    out['records'] = len(records)
    return out


def pass_counts(conn, origin_keys):
    """What became of a pass's notes, read from the note ledger (no new column): promoted (a lasting record),
    proposed (a decision or rule that waits for the person), kept, dropped, left."""
    keys = list(origin_keys)
    rows = []
    for start in range(0, len(keys), 500):
        part = keys[start:start + 500]
        rows.extend(conn.execute('SELECT disposition,record_refs_json FROM pm65_consolidation_items WHERE origin_key IN (' +
                                 ','.join('?' for _ in part) + ')', part).fetchall())
    out = _counts(rows)
    out['left'] += len(keys) - len(rows)
    return out


def in_words(counts):
    saved = counts['promoted'] + counts['proposed']
    parts = []
    if counts['promoted']:
        parts.append(str(counts['promoted']) + ' saved as lasting memory')
    if counts['proposed']:
        parts.append(str(counts['proposed']) + ' proposed as a decision or rule for the person to accept')
    if counts['kept']:
        parts.append(str(counts['kept']) + ' kept as notes')
    if counts['dropped']:
        parts.append(str(counts['dropped']) + ' dropped')
    if counts['left']:
        parts.append(str(counts['left']) + ' left undecided')
    text = 'This pass: ' + (', '.join(parts) if parts else 'no notes') + '.'
    if not saved:
        text += (' Nothing became lasting memory. That is right only when no note holds a fact, an open task, a '
                 'decision or a rule worth keeping; kept notes are history, not memory a later chat relies on.')
    return text


def activity(durable, continuity, now_ms, *, days=7, passes=5):
    """What tidy-up passes did lately, for the control panel, health and the watcher: numbers and dates only.
    `learned`: the records passes made in the last `days` days (from the store's own promotion rows) and those a
    checkpoint's "remember" made; the last
    passes with what became of their notes; how many notes passes decided in those days."""
    since = now_ms - days * 86400000
    stamp = datetime.fromtimestamp(since / 1000, tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%S')
    made = {(row[0], row[1]) for row in durable.execute(
        'SELECT kind, ref_id FROM checkpoint_promotions WHERE promoted_ts>=?', (stamp,))}
    # 8.1.0: and what checkpoint calls saved with "remember": the saves under the reserved output that no pass made.
    remembered = set()
    for row in durable.execute("SELECT c.result_json FROM pm_commits c JOIN pm_request_actions a ON a.operation_id=c.operation_id AND "
                               "a.store_epoch=c.store_epoch WHERE c.operation_type='commit_memory' AND c.committed_at_ms>=? AND a.output_refs_json=?",
                               (since, json.dumps([TIDY_OUTPUT]))):
        with contextlib.suppress(ValueError, TypeError, AttributeError):
            remembered.update((ref.get('kind'), ref.get('id')) for ref in json.loads(row[0]).get('records') or [])
    made |= remembered
    proposed = sum(1 for kind, _ in made if kind in PROPOSE_KINDS)
    out = {'days': days, 'learned': {'promoted': len(made) - proposed, 'proposed': proposed, 'records': len(made), 'remembered': len(remembered)},
           'passes': [], 'passes_in_days': 0, 'notes_decided_in_days': 0}
    exists = lambda name: continuity.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
    if not exists('pm65_consolidation_passes'):
        return out
    out['passes_in_days'] = continuity.execute('SELECT COUNT(*) FROM pm65_consolidation_passes WHERE created_ms>=?', (since,)).fetchone()[0]
    if exists('pm65_consolidation_decisions'):
        out['notes_decided_in_days'] = continuity.execute(
            'SELECT COUNT(DISTINCT origin_key) FROM pm65_consolidation_decisions WHERE decided_ms>=?', (since,)).fetchone()[0]
    for row in continuity.execute('SELECT pass_id, state, origins_json, created_ms, updated_ms FROM pm65_consolidation_passes '
                                  'ORDER BY created_ms DESC LIMIT ?', (passes,)):
        try:
            keys = [x['origin_key'] for x in json.loads(row['origins_json'])]
        except (ValueError, TypeError, KeyError):
            continue
        out['passes'].append({'state': row['state'], 'started_ms': row['created_ms'], 'ended_ms': row['updated_ms'],
                              'notes': len(keys), **pass_counts(continuity, keys)})
    return out


def done_between(durable, continuity, start_ms, end_ms):
    """8.3.0: what became of notes between two moments (what evening sorting did, for the control panel): the notes that
    were decided, and the records made of them, saved or proposed. Numbers only."""
    stamp = lambda ms: datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%S')  # noqa: E731
    made = {(row[0], row[1]) for row in durable.execute(
        'SELECT kind, ref_id FROM checkpoint_promotions WHERE promoted_ts>=? AND promoted_ts<=?', (stamp(start_ms), stamp(end_ms) + '~'))}
    alone = set()
    for row in durable.execute("SELECT c.result_json FROM pm_commits c JOIN pm_request_actions a ON a.operation_id=c.operation_id AND "
                               "a.store_epoch=c.store_epoch WHERE c.operation_type='commit_memory' AND c.committed_at_ms BETWEEN ? AND ? "
                               'AND a.output_refs_json=?', (start_ms, end_ms, json.dumps([TIDY_OUTPUT]))):
        with contextlib.suppress(ValueError, TypeError, AttributeError):
            alone.update((ref.get('kind'), ref.get('id')) for ref in json.loads(row[0]).get('records') or [])
    alone -= made
    decided = set()                 # a note that was kept or dropped has a decision row, one that became a record is marked itself
    for table, query in (('pm65_consolidation_decisions', 'SELECT DISTINCT origin_key FROM pm65_consolidation_decisions WHERE decided_ms BETWEEN ? AND ?'),
                         ('pm65_consolidation_items', "SELECT origin_key FROM pm65_consolidation_items WHERE category='candidate' AND "
                          "disposition IN ('promoted','read_back') AND updated_ms BETWEEN ? AND ?")):
        if continuity.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            decided.update(row[0] for row in continuity.execute(query, (start_ms, end_ms)))
    proposed = sum(1 for kind, _ in made | alone if kind in PROPOSE_KINDS)
    return {'sorted': len(decided) + len(alone), 'saved': len(made | alone) - proposed, 'proposed': proposed}


def nothing_learned(numbers, *, days=7, decided=30):
    """The watcher's question: did passes run for `days` days, decide `decided` notes or more, and save none?"""
    return bool(numbers and numbers.get('days') == days and numbers.get('passes_in_days', 0) >= 1 and
                numbers.get('notes_decided_in_days', 0) >= decided and not (numbers.get('learned') or {}).get('records'))


# ----------------------------------------------------------------------------------------------- the save, step by step

def _call(control, operation, **fields):
    checkpoints = control.v.load_module('pm801_tidy_inner', 'memory_v62_checkpoint.py')
    return checkpoints.inner_call(control, operation, **fields)


def _step_id(control, name):
    return str(uuid.uuid5(uuid.UUID(control.r['operation_id']), 'tidy-up-' + name))


def _refused(control, step, reply, *, saved=False, again=False):
    error = reply.get('error') or {}
    code = error.get('code') or 'CONSOLIDATION_PROMOTION_FAILED'
    text = str(error.get('message') or 'no reason given')[:400]
    if again:
        message = ('Saving these notes was interrupted at the step "' + step + '" (' + text + '). Send the identical call '
                   'again, with the same operation_id: it finishes what was begun and makes nothing twice.')
    elif saved:
        message = ('The records were saved, and the step "' + step + '" after the save did not finish (' + text + '). Send '
                   'the identical call again, with the same operation_id, to finish it.')
    else:
        message = ('Saving these notes as lasting records stopped at the step "' + step + '" (' + text + '). Nothing was '
                   'saved and the notes are back in the queue; fix what the message names and send them again with a '
                   'new operation_id.')
    details = {'tidy_up_step': step, 'step_error': code}
    if isinstance(error.get('details'), dict):
        details['step_details'] = {k: error['details'][k] for k in list(error['details'])[:8]}
    if error.get('retry_action'):
        details['step_retry_action'] = error['retry_action']
    control.f.fail(code, message, **details)


def _note_text(row):
    value = json.loads(row['entry_json'])
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True)


def _record(control, spec, notes, day):
    """The record one promote or propose makes. `notes`: the ledger rows of its notes, the item's own first."""
    kind = spec['kind']
    summary = spec['summary'].strip()
    said = []
    for row in notes:
        text = _note_text(row).strip()
        if text and text not in said:
            said.append(text)
    source = '\n'.join(said)[:TEXT_LIMITS['body']]
    if kind == 'artifact':
        content = {'path': spec['path'], 'description': summary}
    elif kind == 'task':
        content = {'summary': summary}
        if 'next_action' in spec:
            content['next_action'] = spec['next_action']
    elif kind == 'step':
        content = {'summary': summary}
        details = spec.get('details') or (source if source and source != summary else None)
        if details:
            content['details'] = details
    else:
        content = {'summary': summary, 'body': spec.get('body') or source or summary}
        if 'rationale' in spec:
            content['rationale'] = spec['rationale']
    identity = spec.get('id') or (PREFIX[kind] + '-' + day + '-' +
                                  control.v.digest(sorted(row['origin_key'] for row in notes))[:8])
    evidence = [{'from': 'checkpoint_note', 'checkpoint_id': row['checkpoint_id'], 'field': row['field']} for row in notes[:12]]
    return {'action': 'create', 'kind': kind, 'id': identity, 'expected_version': 0, 'content': content,
            'evidence_refs': evidence}


def _state(control, items):
    """Read, without changing anything: this task's open pass and its frozen notes, the ledger rows of the notes to
    save, and what an earlier attempt of this same call already made (its batch, its anchor)."""
    c, v, r = control.c, control.v, control.r
    from memory_v65_consolidation_batches import read_pass, read_batch
    plan_op = _step_id(control, 'plan')
    with c.connection(maintenance=True) as conn:
        task = control._task(conn)
        actor = {k: task[k] for k in ('host_session_key', 'agent_id', 'task_run_id')}
    anchor_key = v.digest({'owner': actor, 'operation': 'checkpoint_task', 'operation_id': _step_id(control, 'anchor')})
    with c.connection(plane='continuity', maintenance=True) as conn:
        c._assert_continuity(conn)
        rows = []
        if v.table_exists(conn, 'pm65_consolidation_passes'):
            rows = conn.execute("SELECT pass_id FROM pm65_consolidation_passes WHERE project_id=? AND store_epoch=? AND "
                                "task_run_id=? AND host_session_key=? AND agent_id=? AND state='open' LIMIT 2",
                                tuple(r[k] for k in OWNER)).fetchall()
        control.need(len(rows) == 1, 'CONSOLIDATION_PASS_MISSING',
                     'A note becomes a lasting record inside an open pass that holds it. Call memory_consolidation_begin '
                     'with these notes first, then send this call again with a new operation_id. Nothing was saved.')
        passed, frozen = read_pass(control, conn, rows[0][0])
        by_key = {x['origin_key']: x for x in frozen}
        seen = set()
        for item in items:
            keys = [item['origin_key'], *item.get('origins', [])]
            control.need(not (set(keys) & seen), 'VALIDATION_ERROR',
                         'A note can go into one record only: an origin_key appears twice among the notes to save. '
                         'Nothing was saved.')
            seen.update(keys)
            control.need(all(key in by_key for key in keys), 'OWNER_MISMATCH',
                         'A note to save is not in this task\'s open pass (the pass holds the notes named at '
                         'memory_consolidation_begin). Nothing was saved.')
            own = by_key[item['origin_key']]
            control.need(own['checkpoint_id'] == item['checkpoint_id'] and own['payload_sha256'] == item['payload_sha256'] and
                         own['decision_revision'] == item['expected_revision'], 'STALE_DISPOSITION',
                         'A note to save changed since the pass began; read the current queue. Nothing was saved.')
        batch = descriptor = None
        found = conn.execute('SELECT batch_id FROM pm65_consolidation_batches WHERE plan_operation_id=?', (plan_op,)).fetchone()
        if found is not None:
            batch, _, descriptor, _ = read_batch(control, conn, found[0])
        ledger = {}
        for key in seen:
            row = conn.execute('SELECT * FROM pm65_consolidation_items WHERE origin_key=?', (key,)).fetchone()
            control.need(row is not None, 'REQUEST_RECOVERY_INCOMPLETE', 'A note of the pass is not registered.')
            ledger[key] = dict(row)
            if batch is None:
                carried = row['disposition'] == 'superseded' and conn.execute(
                    'SELECT 1 FROM pm65_consolidation_lineage WHERE origin_key=?', (key,)).fetchone() is not None
                control.need(row['batch_operation_id'] is None and (row['disposition'] == 'undecided' or carried),
                             'CONSOLIDATION_ITEM_LOCKED', 'A note to save is already saved or decided; read the current '
                             'queue. Nothing was saved.')
        anchor = conn.execute('SELECT checkpoint_id,payload_sha256 FROM checkpoints WHERE idempotency_key=?', (anchor_key,)).fetchone()
        latest = conn.execute('SELECT last_checkpoint_id FROM pm_task_state WHERE task_run_id=?', (r['task_run_id'],)).fetchone()
    return {'pass': passed, 'frozen': by_key, 'ledger': ledger, 'batch': batch, 'descriptor': descriptor,
            'anchor': dict(anchor) if anchor else None, 'latest': latest[0] if latest else None}


def _anchor_payload(control, state, saving):
    """The anchor checkpoint the batch needs. It becomes this task's newest checkpoint, the one a recovery reads, so
    it carries the newest checkpoint's own working notes forward word for word (marked derived: they are copies, not
    new notes to sort). When that checkpoint belongs to another request, a plain note of this pass stands in."""
    c, v, r = control.c, control.v, control.r
    checkpoints = v.load_module('pm801_tidy_checkpoint', 'memory_v62_checkpoint.py')
    carried = None
    if state['latest']:
        try:
            saved = checkpoints.read_exact(control, state['latest'])['payload']
        except Exception:        # an older or foreign newest checkpoint: the plain note below
            saved = None
        if (type(saved) is dict and saved.get('payload_version') == 3 and
                (saved.get('active_request_ref') or {}).get('id') == r['active_request_ref']['id']):
            carried = saved
    payload = {'payload_version': 3}
    if carried is not None:
        for field in tuple(c.L.CHECKPOINT_REQUIRED_FIELDS) + tuple(c.L.CHECKPOINT_OPTIONAL_LIST_FIELDS):
            if field in carried:
                payload[field] = copy.deepcopy(carried[field])
        payload['working_files'] = [entry['path'] if isinstance(entry, dict) and 'path' in entry else entry
                                    for entry in payload.get('working_files', []) if isinstance(entry, (str, dict))]
        payload['working_files'] = [entry for entry in payload['working_files'] if isinstance(entry, str)]
    else:
        payload.update(objective='Tidy-up pass: checkpoint notes sorted into lasting memory.',
                       current_subtask='Tidy-up pass.', exact_next_action='Continue the current request.',
                       last_completed=str(saving) + ' checkpoint note(s) chosen to become lasting records.')
    return payload


def _references(state, keys):
    grouped = {}
    for key in sorted(keys):
        frozen = state['frozen'][key]
        entry = grouped.setdefault(frozen['checkpoint_id'], {'checkpoint_id': frozen['checkpoint_id'],
                                                             'payload_sha256': frozen['payload_sha256'], 'origin_keys': []})
        entry['origin_keys'].append(key)
    return [grouped[name] for name in sorted(grouped)]


def _finish(control, batch_id):
    """After the save: bring the note ledger in line with the save's receipt, then read the records back."""
    repaired = _call(control, 'consolidation_repair', operation_id=_step_id(control, 'ledger'), batch_id=batch_id)
    if not repaired.get('ok') or (repaired.get('data') or {}).get('state') != 'committed':
        _refused(control, 'note ledger', repaired, saved=True)
    read_back = False
    for attempt in range(6):
        follow = _call(control, 'consolidation_follow_up', operation_id=_step_id(control, 'read-back-' + str(attempt)),
                       batch_id=batch_id, max_jobs=10)
        data = follow.get('data') or {}
        if follow.get('ok') and data.get('read_back_verified'):
            read_back = True
            break
        if not (follow.get('ok') and follow.get('replayed')):
            break                     # a fresh look that is not complete yet: the jobs need more time
    return read_back, (repaired.get('data') or {}).get('active_request_ref')


def run(control, items):
    """Save the notes that the call promotes or proposes. Returns what was made, for the call's own receipt."""
    c, v, r = control.c, control.v, control.r
    state = _state(control, items)
    base = {'active_request_ref': copy.deepcopy(r['active_request_ref'])}
    if 'task_fence' in r:
        base['task_fence'] = r['task_fence']
    waiting, chosen = [], list(items)
    batch = state['batch']
    if batch is None:
        # The cap on proposals that wait for the person: past it a propose is not saved and its note stays queued.
        proposing = [item for item in chosen if item['disposition'] == 'propose']
        if proposing:
            limit = proposals_max(control)
            with c.connection(maintenance=True) as conn:
                room = max(0, limit - proposals_waiting(conn))
            for item in proposing[room:]:
                chosen.remove(item)
                waiting.append(item)
    else:
        inside = set(state['descriptor']['origin_records'])
        for item in list(chosen):
            if item['origin_key'] not in inside:
                chosen.remove(item)
                waiting.append(item)
    outcome = {'waiting': waiting, 'results': [], 'records': [], 'batch_id': None, 'read_back_verified': False,
               'active_request_ref': None, 'proposals_max': proposals_max(control) if waiting else None}
    if not chosen:
        return outcome
    if batch is None:
        for item in chosen:
            gone = deleted_by_the_person(control, item[item['disposition']])
            control.need(gone is None, 'VALIDATION_ERROR', 'The person deleted a memory that says exactly this (' + str((gone or {}).get('id')) +
                         '): "' + item[item['disposition']]['summary'].strip()[:120] + '". Give that note the disposition rejected and send the '
                         'others again with a new operation_id. Nothing was saved.')
    day = datetime.fromtimestamp(c.now() / 1000, tz=timezone.utc).strftime('%Y%m%d')
    mutations, mapping = [], {}
    for item in chosen:
        keys = [item['origin_key'], *item.get('origins', [])]
        spec = dict(item[item['disposition']])
        if batch is not None and 'id' not in spec:          # the same call again: the ID the first attempt gave
            spec['id'] = state['descriptor']['origin_records'][item['origin_key']][0]['id']
        record = _record(control, spec, [state['ledger'][key] for key in keys], day)
        mutations.append(record)
        for key in keys:
            mapping[key] = [{'kind': record['kind'], 'id': record['id']}]
    targets = [{'kind': m['kind'], 'id': m['id']} for m in mutations]
    control.need(len({(t['kind'], t['id']) for t in targets}) == len(targets), 'VALIDATION_ERROR',
                 'Two of the records to make have the same kind and id. Nothing was saved.')
    outputs = {TIDY_OUTPUT: targets}
    committed = batch is not None and batch['state'] == 'committed'
    if batch is not None and batch['state'] == 'stale':
        control.f.fail('CONSOLIDATION_BATCH_CLOSED', 'An earlier attempt of this call did not save and was undone; its notes '
                       'are back in the queue. Send them again with a new operation_id.', tidy_up_step='plan')
    if batch is None:
        with c.connection(maintenance=True) as conn:
            for target in targets:
                control.need(conn.execute('SELECT 1 FROM pm_records WHERE kind=? AND record_id=?',
                                          (target['kind'], target['id'])).fetchone() is None, 'VALIDATION_ERROR',
                             'A ' + target['kind'] + ' with the id ' + target['id'][:96] + ' exists already. Leave "id" out or '
                             'choose another one. Nothing was saved.')
        anchor = state['anchor']
        if anchor is None:
            made = _call(control, 'checkpoint_task', operation_id=_step_id(control, 'anchor'),
                         payload=_anchor_payload(control, state, len(mapping)), trigger='consolidation_anchor',
                         anchor_content='derived_only', consolidates=_references(state, mapping), **base)
            if not made.get('ok'):
                _refused(control, 'anchor checkpoint', made)
            anchor = {'checkpoint_id': made['data']['checkpoint_id'], 'payload_sha256': made['data']['payload_sha256']}
        planned = _call(control, 'consolidation_plan', operation_id=_step_id(control, 'plan'), pass_id=state['pass']['pass_id'],
                        anchor_id=anchor['checkpoint_id'], payload_sha256=anchor['payload_sha256'], items=mutations,
                        output_records=outputs, origin_records=mapping, **base)
        if not planned.get('ok'):
            _refused(control, 'plan', planned)
        plan = planned['data']['batch']
        batch = {'batch_id': plan['batch_id'], 'operation_id': plan['operation_id'], 'anchor_id': plan['anchor_id']}
        action, action_sha, reserve_op = plan['action_template'], plan['action_sha256'], plan['reservation_operation_id']
    else:
        action = state['descriptor']['action_template']
        action_sha = state['descriptor']['action_sha256']
        reserve_op = str(uuid.uuid5(uuid.UUID(batch['operation_id']), 'reserve-action'))
        if not committed:
            # Did the interrupted attempt's save go through? Its own receipt says so; nothing is sent twice.
            seen = _call(control, 'operation_status', operation_id=batch['operation_id'])
            if seen.get('ok'):
                committed = True
            elif (seen.get('error') or {}).get('code') != 'NOT_FOUND':
                _refused(control, 'look up the earlier save', seen, again=True)
    outcome['batch_id'] = batch['batch_id']
    if not committed:
        reserved = _call(control, 'request_plan_action', operation_id=reserve_op, action=action, action_sha256=action_sha, **base)
        prepared = None
        if reserved.get('ok'):
            prepared = _call(control, 'prepare_context', query='tidy-up pass: save checkpoint notes as lasting records',
                             intent='implementation', input_mode='current_request', response_format='compact', max_records=0,
                             budget={'max_bytes': 1048576}, **base)
        saved = None
        if prepared is not None and prepared.get('ok') and (prepared.get('data') or {}).get('context_id'):
            saved = _call(control, 'promote_task_checkpoint', operation_id=batch['operation_id'],
                          checkpoint_id=batch['anchor_id'], consolidation_batch_id=batch['batch_id'],
                          context_id=prepared['data']['context_id'], action_id=action['action_id'],
                          expected_observation_revision=0, items=mutations, output_records=outputs, wait_for='follow_up',
                          budget={'max_bytes': 65536}, **base)
        failed, step = ((reserved, 'reserve the save') if not reserved.get('ok') else
                        (prepared, 'prepare') if saved is None else (saved, 'save'))
        if saved is None or not (saved.get('ok') or saved.get('durable_committed') is True):
            # Not saved, as far as this call knows. The batch's own repair reads the save's receipt: when there is
            # none it gives the notes back to the queue; when the save did go through it records that.
            undone = _call(control, 'consolidation_repair', operation_id=_step_id(control, 'undo'), batch_id=batch['batch_id'])
            state_now = (undone.get('data') or {}).get('state') if undone.get('ok') else None
            if state_now == 'stale':
                _refused(control, step, failed)
            if state_now != 'committed':
                _refused(control, step, failed, again=True)
    read_back, advanced = _finish(control, batch['batch_id'])
    with c.connection(plane='continuity', maintenance=True) as conn:
        c._assert_continuity(conn)
        rows = {key: dict(conn.execute('SELECT disposition,record_refs_json FROM pm65_consolidation_items WHERE origin_key=?',
                                       (key,)).fetchone()) for key in mapping}
    made = {}
    for item in chosen:
        refs = json.loads(rows[item['origin_key']]['record_refs_json'] or '[]')
        control.need(len(refs) == 1, 'REQUEST_RECOVERY_INCOMPLETE', 'A saved note does not point to its record.')
        ref = {k: refs[0][k] for k in ('kind', 'id', 'version', 'status')}
        made[(ref['kind'], ref['id'])] = ref
        word = 'proposed' if item['disposition'] == 'propose' else 'promoted'
        for key in [item['origin_key'], *item.get('origins', [])]:
            outcome['results'].append({'origin_key': key, 'disposition': word, 'record': copy.deepcopy(ref),
                                       'batch_id': batch['batch_id']})
    outcome.update(records=[made[key] for key in sorted(made)], read_back_verified=read_back, active_request_ref=advanced)
    return outcome


def earlier_save(control):
    """The same call again, after its save went through: the request reference that save advanced to, read from the
    save's own receipt. None when this call has saved nothing yet. Changes nothing."""
    c, v, r = control.c, control.v, control.r
    with c.connection(plane='continuity', maintenance=True) as conn:
        c._assert_continuity(conn)
        if not v.table_exists(conn, 'pm65_consolidation_batches'):
            return None
        row = conn.execute('SELECT operation_id FROM pm65_consolidation_batches WHERE plan_operation_id=?',
                           (_step_id(control, 'plan'),)).fetchone()
    if row is None:
        return None
    with c.connection(maintenance=True) as conn:
        saved = conn.execute("SELECT result_json FROM pm_commits WHERE owner_key=? AND operation_id=? AND "
                             "operation_type='promote_task_checkpoint' AND task_run_id=?",
                             (control.f._owner(), row[0], r['task_run_id'])).fetchone()
    if saved is None:
        return None
    reference = v.strict_loads(saved[0]).get('active_request_ref')
    return copy.deepcopy(reference) if type(reference) is dict else None


def waiting_results(outcome):
    return [{'origin_key': key, 'disposition': 'undecided', 'waiting': 'review_full'}
            for item in outcome['waiting'] for key in [item['origin_key'], *item.get('origins', [])]]


def read_back_pending(control, conn, pass_id):
    """consolidation_end: the saved batches of this pass whose records were not read back yet."""
    return [row[0] for row in conn.execute("SELECT batch_id FROM pm65_consolidation_batches WHERE pass_id=? AND "
                                           "state='committed' AND read_back_ms IS NULL ORDER BY batch_no", (pass_id,))]


def read_back_now(control, batch_ids):
    """consolidation_end, before it decides: try the read-back of each such batch once (the jobs may have finished
    since the save). Outside every lock, like the follow-up call itself."""
    for index, batch_id in enumerate(batch_ids[:3]):
        _call(control, 'consolidation_follow_up', operation_id=_step_id(control, 'end-read-back-' + str(index)),
              batch_id=batch_id, max_jobs=10)
