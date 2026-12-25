# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.1.0: a checkpoint call may also say what lasts: "remember", one to ten facts, saved in that same call.

Until 8.0.5 a fact became a lasting record in five to eight calls (a preparation, a planned save, the save itself, or a
whole tidy-up pass on the note that held it). Now a chat adds them to the checkpoint it saves anyway:
    "remember": [{"kind": "step", "summary": "<the fact>"}]
with the fields a tidy-up's promote and propose take (memory_v801_tidy_up.SPEC_FIELDS). A step, a task or an artifact
becomes a lasting record; a decision or a constraint is saved as proposed, so it waits for the person and applies only
after they accept it.

Before the checkpoint is saved the engine makes the guarded save's own calls on the chat's behalf
(memory_v62_checkpoint.inner_call): one prepare_context, then for each group of facts request_plan_action and
commit_memory. Every check of each of those calls runs as if the chat had made it, and each leaves its usual receipt;
nothing here writes a store. The records go under the tidy-up's reserved output, which no request declares. A fact that
is exactly the result the request declared goes under that result instead, so the request can be completed next.

The checkpoint then names the records in its notes. A fact whose save is refused goes into the checkpoint's evidence,
word for word: it is not lost, and a later tidy-up finds it there. The reply says which is which. A fact this project
holds already in the same words is not saved a second time, and one the person deleted is not saved again.

A chat that has never prepared may use it, because it only adds records and never changes one; what the engine prepared
for itself is then not the chat's: the chat still has to prepare (and so read the rules that always apply) before it
commits or completes anything. After a compaction, or when its lease changed, a chat prepares first, as for any save:
until it has, its facts stay in the checkpoint.

Every inner call has an operation ID made from the calling one's, so the same call sent again finds what the first
attempt saved and makes nothing twice.
"""
import copy
import json
import re
import time
import uuid
from datetime import datetime, timezone

import memory_v801_tidy_up as tidy

MOST = 10
MOST_BYTES = 32768         # all facts of one call together, so that they fit into the save and, if it is refused, into the checkpoint
ENDED = ('done', 'completed', 'cancelled', 'closed')       # a task that ended is no reason not to save the same task anew
SAVE_SECONDS = 30          # a call that saves makes several calls of its own: it gets the longest time a call may take
MARK = 'pm810_remember_operation'
ASKED = ', what this request asked for'
SAME_FIELDS = ('evidence', 'user_constraints', 'open_questions', 'provisional_hypotheses')
LINE = re.compile(r'^Lasting record (?:step|task|artifact|decision|constraint) \S+(?: \([a-z_]+\))?(?P<asked>, what this request asked for)?'
                  r'(?P<same>(?:, in the same words as [a-z_]+ \d{1,3})*)$')


def check(control, facts):
    """The shape of "remember", before anything is saved."""
    control.need(type(facts) is list and 1 <= len(facts) <= MOST, 'VALIDATION_ERROR',
                 '"remember" is a list of 1 to ' + str(MOST) + ' facts: [{"kind": "step" | "task" | "artifact" | "decision" | '
                 '"constraint", "summary": "<what to remember>"}]. Nothing was saved.')
    names = set()
    for number, fact in enumerate(facts, 1):
        mode = 'propose' if type(fact) is dict and fact.get('kind') in tidy.PROPOSE_KINDS else 'promote'
        try:
            tidy.check_item(control, {'disposition': mode, mode: fact, 'origin_key': '0' * 64})
        except control.v.PMError as error:
            text = str(error)
            for word in ('promote', 'propose'):
                text = text.replace('"' + word + '" is ', 'it is ').replace(word + '.', '')
            kinds = '' if type(fact) is dict and fact.get('kind') in tidy.SPEC_FIELDS else (
                ' The kinds are step, task, artifact, decision and constraint.')
            control.f.fail('VALIDATION_ERROR', 'Fact ' + str(number) + ' of "remember": ' + text + kinds, field='remember')
        if 'id' in fact:
            control.need((fact['kind'], fact['id']) not in names, 'VALIDATION_ERROR',
                         'Two of the facts have the same kind and id. Nothing was saved.')
            names.add((fact['kind'], fact['id']))
    control.need(all('id' in fact for fact in facts) or len({(f['kind'], f['summary'].strip()) for f in facts}) == len(facts),
                 'VALIDATION_ERROR', 'The same fact is in the list twice. Nothing was saved.')
    control.need(len(control.v.canonical(facts).encode()) <= MOST_BYTES, 'VALIDATION_ERROR', 'The facts of one call may take '
                 '32 KB together. Say them shorter or send them with two checkpoints. Nothing was saved.')


def text_of(fact):
    """A fact as one checkpoint note."""
    more = fact.get('details') or fact.get('body') or fact.get('next_action') or fact.get('path')
    return fact['summary'].strip() + ('\n' + more.strip() if more and more.strip() != fact['summary'].strip() else '')


def content_of(fact):
    summary = fact['summary'].strip()
    if fact['kind'] == 'artifact':
        return {'path': fact['path'], 'description': summary}
    out = {'summary': summary}
    for name in ('details', 'next_action', 'body', 'rationale'):
        if name in fact:
            out[name] = fact[name]
    if fact['kind'] in tidy.PROPOSE_KINDS:
        out.setdefault('body', summary)
    return out


def _step(control, name):
    return str(uuid.uuid5(uuid.UUID(control.r['operation_id']), 'remember-' + name))


def _known(control, fact):
    """A record of this project that says the same already: {'kind','id','version','status'}, or None. An id that is
    taken by something else is refused here, before anything is saved."""
    c, v = control.c, control.v
    summary = fact['summary'].strip()
    field = 'description' if fact['kind'] == 'artifact' else 'summary'
    with c.connection(maintenance=True) as conn:
        rows = conn.execute(
            'SELECT r.record_id, r.status, r.current_version, v.payload_json FROM pm_records r JOIN pm_versions v ON v.kind=r.kind '
            'AND v.record_id=r.record_id AND v.version=r.current_version WHERE r.kind=? AND r.deleted_at_ms IS NULL AND '
            "(instr(v.payload_json, ?)>0 OR r.record_id=?) AND r.status NOT IN ('deleted','rejected','superseded','retired','withdrawn')",
            (fact['kind'], json.dumps(summary, ensure_ascii=False)[1:-1], fact.get('id', ''))).fetchall()
        for row in rows:
            content = v.strict_loads(row['payload_json']).get('content') or {}
            same = str(content.get(field) or '').strip() == summary and (fact['kind'] != 'artifact' or content.get('path') == fact['path'])
            if fact['kind'] == 'task' and row['status'] in ENDED and row['record_id'] != fact.get('id'):
                continue
            if same and fact.get('id', row['record_id']) == row['record_id']:
                return {'kind': fact['kind'], 'id': row['record_id'], 'version': row['current_version'], 'status': row['status']}
        if 'id' in fact:
            taken = conn.execute('SELECT 1 FROM pm_records WHERE kind=? AND record_id=?', (fact['kind'], fact['id'])).fetchone()
            control.need(taken is None, 'VALIDATION_ERROR', 'A ' + fact['kind'] + ' with the id ' + fact['id'] + ' exists already '
                         'and says something else. Leave "id" out or choose another one. Nothing was saved.')
    return None


def request_now(control):
    """The selected active request (its reference, its body and the results that have a save already) and the chat's task
    row, read as the checkpoint's own short form reads them."""
    with control.c.connection(maintenance=True) as conn:
        task, _, _ = control._read_task(conn)
        chosen = [b for b in control._bindings(conn) if b['selected'] == 1 and b['binding_state'] == 'active']
        control.need(len(chosen) == 1, 'REQUEST_BINDING_REQUIRED', 'This chat has no selected active request to save for: capture '
                     'the request first (request_capture). Nothing was saved.')
        _, head = control.c._head(conn, 'task', chosen[0]['active_request_id'])
        control.need(head is not None and isinstance(head.get('content', {}).get('request'), dict), 'RECOVERY_REQUIRED', 'Request head missing.')
        planned = conn.execute('SELECT output_refs_json FROM pm_request_actions WHERE active_request_id=?', (chosen[0]['active_request_id'],)).fetchall()
        return (control._ref(chosen[0], head, task['input_revision']), head['content']['request'],
                {name for row in planned for name in json.loads(row[0])}, task)


def _declared_for(body, content, done):
    """The result the request declared that this record is, word for word, or None: every field its condition expects is
    in the record, and nothing was saved under it before."""
    for output in body['required_outputs']:
        mine = [x for x in body['completion_conditions'] if x.get('output_id') == output]
        if output not in done and mine and all(x['validator'] == 'manifest_fields_equal' for x in mine) and \
                all(type(x['expected']) is dict and all(content.get(k) == value for k, value in x['expected'].items()) for x in mine):
            return output
    return None


def _saved_before(control, name):
    """What an earlier attempt of this same call saved in this group: its receipt's result, or None."""
    with control.c.connection(maintenance=True) as conn:
        row = conn.execute("SELECT result_json FROM pm_commits WHERE owner_key=? AND operation_id=? AND operation_type='commit_memory' "
                           'AND task_run_id=?', (control.f._owner(), _step(control, name), control.r['task_run_id'])).fetchone()
    return control.v.strict_loads(row[0]) if row is not None else None


def _call(control, operation, **fields):
    checkpoints = control.v.load_module('pm810_remember_inner', 'memory_v62_checkpoint.py')
    if 'task_fence' in control.r:
        fields['task_fence'] = control.r['task_fence']
    try:
        return checkpoints.inner_call(control, operation, **fields)
    except control.v.PMError as error:            # above all: no time is left for one more call
        return {'ok': False, 'error': {'code': getattr(error, 'code', None), 'message': str(error)}}


def _as_it_was(control, task, context):
    """The chat had never prepared: what the engine prepared for its own save is taken back, so the chat still has to."""
    from memory_v65_lifecycle import locked
    c = control.c
    with locked(control):
        with c.connection(write=True, maintenance=True, publish_unchanged=False) as conn:
            conn.pm_authorized = True
            conn.execute('UPDATE pm_task_runs SET baseline_required=1,request_recovered_generation=?,request_recovery_hash=? '
                         'WHERE task_run_id=? AND context_generation=?', (task['request_recovered_generation'], task['request_recovery_hash'],
                                                                          task['task_run_id'], task['context_generation']))
            conn.execute('UPDATE pm_contexts SET revoked_at_ms=? WHERE context_id=? AND revoked_at_ms IS NULL', (c.now(), context))


def _why(reply):
    error = reply.get('error') or {}
    out = {'code': error.get('code') or 'NOT_SAVED', 'message': str(error.get('message') or 'no reason given')[:500]}
    if error.get('retry_action'):
        out['retry_action'] = error['retry_action']
    return out


def run(control):
    """Save the call's facts. Never raises for a refused save (the checkpoint matters more): what could not be saved
    comes back as `unsaved`, with the reason. {'records', 'unsaved', 'reference', 'context_id', 'refusal', 'waiting'}."""
    facts = control.r['remember']
    c, v = control.c, control.v
    if 'deadline_ms' not in control.r:
        c.deadline = max(c.deadline, time.monotonic() + SAVE_SECONDS)
    out = {'records': [], 'unsaved': [], 'deleted': [], 'reference': None, 'context_id': None, 'refusal': None, 'waiting': 0,
           'asked': [], 'words': {_identity(control, fact, index): fact['summary'] for index, fact in enumerate(facts)}}
    earlier = [_saved_before(control, name) for name in ('declared', 'facts')]
    if any(earlier):                      # this same call again: its records are saved already
        out['asked'] = [ref.get('id') for ref in (earlier[0] or {}).get('records') or []]
        for result in earlier:
            if result is not None:
                out['records'] += [{k: ref.get(k) for k in ('kind', 'id', 'version', 'status')} for ref in result['records']]
        out['reference'] = request_now(control)[0]
        saved = {(ref['kind'], ref['id']) for ref in out['records']}
        for index, fact in enumerate(facts):
            if (fact['kind'], _identity(control, fact, index)) not in saved and _known(control, dict(fact, id=_identity(control, fact, index))) is None:
                out['unsaved'].append(fact)
        return out
    fresh = []
    for index, fact in enumerate(facts):
        known = _known(control, fact)
        gone = None if known is not None else tidy.deleted_by_the_person(control, fact)
        if known is not None:
            out['records'].append(dict(known, already=True))
            out['words'][known['id']] = fact['summary']
        elif gone is not None:
            out['deleted'].append(gone)
        else:
            fresh.append((index, fact))
    proposals = [pair for pair in fresh if pair[1]['kind'] in tidy.PROPOSE_KINDS]
    if proposals:
        limit = tidy.proposals_max(control)
        with c.connection(maintenance=True) as conn:
            room = max(0, limit - tidy.proposals_waiting(conn))
        for pair in proposals[room:]:
            fresh.remove(pair)
            out['unsaved'].append(pair[1])
            out['waiting'] += 1
            out['proposals_max'] = limit
    if not fresh:
        return out
    reference, body, planned, task = request_now(control)
    unprepared = bool(task['baseline_required'])
    if unprepared and task['context_generation'] > 0:
        out['refusal'] = {'code': 'CONTEXT_REQUIRED', 'message': 'This chat was compacted, or its lease changed, and it has not prepared '
                          'since. Call memory_prepare_context once (it brings the rules that always apply), then name these facts '
                          'again in a checkpoint.', 'retry_action': 'prepare_context_then_remember'}
        out['unsaved'] += [fact for _, fact in fresh]
        return out
    named = getattr(control, 'advanced_ref', None) or control.r.get('active_request_ref')
    control.need(named is None or named == reference, 'STALE_REQUEST',
                 'active_request_ref is not the current request reference. Leave it out (the engine fills it in) or use the one '
                 'from the latest capture, prepare or plan result. Nothing was saved.')
    prepared = _call(control, 'prepare_context', active_request_ref=reference, query='remember: ' + ' '.join(f['summary'] for _, f in fresh)[:300],
                     intent='implementation', input_mode='current_request', response_format='compact', max_records=0,
                     budget={'max_bytes': 1048576})
    context = (prepared.get('data') or {}).get('context_id') if prepared.get('ok') else None
    if not context:
        out['refusal'] = _why(prepared)
        out['unsaved'] += [fact for _, fact in fresh]
        return out
    out['context_id'] = context
    groups = {'declared': [], 'facts': []}
    taken = None
    for index, fact in fresh:
        record = {'action': 'create', 'kind': fact['kind'], 'id': _identity(control, fact, index), 'expected_version': 0,
                  'content': content_of(fact)}
        output = _declared_for(body, record['content'], planned) if taken is None else None
        if output is not None:
            taken = output
        groups['facts' if output is None else 'declared'].append((record, fact))
    for name, output in (('declared', taken), ('facts', tidy.TIDY_OUTPUT)):
        if not groups[name]:
            continue
        reply = _save(control, name, output, [record for record, _ in groups[name]], body, reference, context)
        if reply.get('ok') or reply.get('durable_committed') is True:
            v.load_module('pm820_remember_background', 'memory_v65_background.py').soon(c.directory)      # 8.2.0
            data = reply.get('data') or {}
            result = data.get('persisted_operation_result') if type(data.get('persisted_operation_result')) is dict else data
            out['records'] += [{k: ref.get(k) for k in ('kind', 'id', 'version', 'status')} for ref in result.get('records') or []]
            if name == 'declared':
                out['asked'] = [ref.get('id') for ref in result.get('records') or []]
            reference = out['reference'] = request_now(control)[0]
        else:
            out['refusal'] = _why(reply)
            out['unsaved'] += [fact for _, fact in groups[name]]
    if unprepared:
        _as_it_was(control, task, context)
        out['context_id'], out['unprepared'] = None, True
    return out


def _identity(control, fact, index):
    day = datetime.fromtimestamp(control.c.now() / 1000, tz=timezone.utc).strftime('%Y%m%d')
    return fact.get('id') or tidy.PREFIX[fact['kind']] + '-' + day + '-' + control.v.digest([control.r['operation_id'], index])[:8]


def _save(control, name, output, records, body, reference, context):
    """Plan the save and make it. The plan names exactly the results and conditions the request captured."""
    operation = _step(control, name)
    conditions = [x for x in body['completion_conditions'] if x.get('output_id') == output]
    expected = {}
    for condition in conditions:
        expected.update(copy.deepcopy(condition['expected']))
    action = {'action_id': 'ACT-' + str(uuid.uuid5(uuid.UUID(operation), 'source-action')), 'action_type': 'source_operation',
              'output_refs': [output], 'condition_refs': [x['condition_id'] for x in conditions], 'original_operation_id': operation,
              'external_key': None, 'may_external_effect': False,
              'expected': {**{k: copy.deepcopy(body[k]) for k in ('workflow_id', 'date_scope', 'scope')}, 'outputs': {output: expected}}}
    setattr(control.c, MARK, operation)            # read by reserved(): only this call's own plan may use the reserved output
    try:
        planned = _call(control, 'request_plan_action', operation_id=_step(control, name + '-plan'), action=action,
                        action_sha256=control.v.digest(action), active_request_ref=reference)
    finally:
        delattr(control.c, MARK)
    if not planned.get('ok'):
        return planned
    return _call(control, 'commit_memory', operation_id=operation, context_id=context, action_id=action['action_id'],
                 expected_observation_revision=0, active_request_ref=reference, mutations=records,
                 output_records={output: [{'kind': record['kind'], 'id': record['id']} for record in records]},
                 wait_for='saved', budget={'max_bytes': 65536})


def reserved(control, action):
    """Whether a planned save under the tidy-up's reserved output is the one a "remember" call is making right now: the
    call that makes it left its operation ID on the engine core it runs in, which no request from outside can do."""
    mark = getattr(control.c, MARK, None)
    return (type(mark) is str and mark == action.get('original_operation_id') and action.get('action_type') == 'source_operation' and
            list(action.get('output_refs')) == [tidy.TIDY_OUTPUT])


def into_payload(payload, outcome):
    """The checkpoint's payload with what became of the facts: the records by name in its notes, and what could not be
    saved in its evidence, word for word. 8.3.0: a record's line also says when it is what the request asked for and
    where the checkpoint has the same words again, so that nobody has to sort those lines a second time (settled)."""
    payload = copy.deepcopy(payload)
    if outcome['records']:
        notes = payload.get('notes')
        lines = [_line(payload, outcome, ref) for ref in outcome['records']]
        payload['notes'] = (list(notes) if type(notes) is list else []) + lines
    if outcome['unsaved']:
        evidence = payload.get('evidence')
        evidence = list(evidence) if type(evidence) is list else []
        payload['evidence'] = evidence + [text for text in map(text_of, outcome['unsaved']) if text not in evidence]
    outcome['left'] = sum(not settled(payload, field, entry) for field in ('last_completed',) + SAME_FIELDS
                          for value in (payload.get(field),) for entry in (value if type(value) is list else [value] if value else []))
    return payload


def _sorted_or_not(outcome):
    left = outcome.get('left')
    return ('"consolidation": "done" (nothing of this checkpoint is left to sort).' if not left else
            '"consolidation" ("done" once the ' + str(left) + ' note' + ('s' if left != 1 else '') + ' of this checkpoint that say more '
            'are sorted, "deferred" to leave them in the queue).')


def _line(payload, outcome, ref):
    line = 'Lasting record ' + ref['kind'] + ' ' + ref['id'] + (' (' + ref['status'] + ')' if ref.get('status') else '')
    if ref['id'] in (outcome.get('asked') or []):
        line += ASKED
    words = _plain((outcome.get('words') or {}).get(ref['id']))
    for field in SAME_FIELDS:
        entries = payload.get(field)
        for number, entry in enumerate(entries if type(entries) is list else [], 1):
            if words and type(entry) is str and _plain(entry) == words:
                line += ', in the same words as ' + field + ' ' + str(number)
    return line


def _plain(text):
    return ' '.join(text.split()).rstrip('.').casefold() if type(text) is str else None


def settled(payload, field, value):
    """8.3.0: whether a line of a checkpoint needs no sorting because the call that saved it said already what lasts: it
    says a remembered fact in the same words, or it is the line on what was done in a request that asked for nothing but
    that fact ("remember this"). It stays in the checkpoint and is found there. Every other line still waits."""
    notes = payload.get('notes') if type(payload) is dict else None
    for note in notes if type(notes) is list else []:
        found = LINE.match(note) if type(note) is str else None
        if not found:
            continue
        if field == 'last_completed' and found.group('asked') and all(type(x) is str and LINE.match(x) for x in notes):
            return True
        for same in re.finditer(r'in the same words as ([a-z_]+) (\d{1,3})', found.group('same') or ''):
            entries = payload.get(same.group(1))
            at = int(same.group(2)) - 1
            if same.group(1) == field and type(entries) is list and 0 <= at < len(entries) and entries[at] == value:
                return True
    return False


def told(outcome):
    """What the reply says about it."""
    out = {'records': copy.deepcopy(outcome['records'])}
    if any(ref.get('status') == 'proposed' for ref in outcome['records']):
        out['proposed_note'] = ('A proposed decision or rule does not apply yet: it waits in the person\'s Review and applies only after '
                                'they accept it.')
    if outcome['unsaved']:
        out['kept_as_notes'] = len(outcome['unsaved'])
        parts = []
        if outcome['waiting']:
            parts.append(str(outcome['waiting']) + ' proposal(s) wait: ' + str(outcome['proposals_max']) + ' proposed decisions and rules '
                         'already wait for the person in this project.')
        if outcome['refusal']:
            out['refusal'] = copy.deepcopy(outcome['refusal'])
            parts.append('The save was refused (' + outcome['refusal']['code'] + '): ' + outcome['refusal']['message'])
        out['message'] = (' '.join(parts) + ' These facts are in this checkpoint\'s evidence, word for word, and not lasting records yet: a '
                          'later tidy-up pass finds them there.')
    if outcome['deleted']:
        out['deleted_by_the_person'] = copy.deepcopy(outcome['deleted'])
        out['deleted_note'] = ('The person deleted a memory with exactly these words, so it was not saved again. When they ask for it now, '
                               'they can put it back in the control panel (Memories, Recently deleted).')
    if outcome.get('unprepared') and outcome['reference'] is not None:
        out['next'] = ('To complete the request, call memory_prepare_context once (this chat has not prepared yet: it brings the rules '
                       'that always apply), then memory_request_complete with its context_id, the active_request_ref of this reply and ' +
                       _sorted_or_not(outcome))
    if outcome['context_id'] and outcome['reference'] is not None:
        out['next'] = ('To complete the request now, call memory_request_complete with this context_id, the active_request_ref of '
                       'this reply and ' + _sorted_or_not(outcome))
        out['context_id'] = outcome['context_id']
    return out
