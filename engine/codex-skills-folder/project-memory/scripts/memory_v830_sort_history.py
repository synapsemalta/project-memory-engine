# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.3.0: notes of earlier chats, sorted in one call.

What earlier chats noted and never made a memory waits in a project-wide list (memory_v801_catch_up). A chat that worked
through it needed about one step for each note: read a page, copy its texts into a checkpoint word for word, claim the task,
prepare, open a pass, decide ten notes at a time, close the pass. Measured with a real model: 40 notes in four minutes and 39
steps, most of the cost for carrying the chat along from step to step.

Now one call of memory_consolidation_disposition with "source": "history" names up to 20 groups of the list and what becomes
of each, and the engine makes those steps itself, each through the public route (memory_v62_checkpoint.inner_call), so every
check runs and every receipt is written as if the chat had made it:
    a checkpoint with the groups' texts word for word -> begin -> dispositions -> end
(the chat claims its task and prepares once, before the first of these calls, as for any pass).
The reply says what was done, brings the next groups of the list, and says what time it is: a chat has no clock of its own.

What the person said as a rule or decided is still only proposed, and the person's Review still has its limit: past it a
proposal is left in the list for later. Every inner call has an operation ID made from the calling one's, so the same call
sent again finishes what the first attempt began and makes nothing twice.
"""
import contextlib
import copy
import re
import time
import uuid

import memory_v801_catch_up as catch_up
import memory_v801_tidy_up as tidy

MOST = 20
MOST_SAVED = 10                  # of them, those that become a record: one save, prepared once
SECONDS = 60                     # a call that sorts makes many calls of its own
NEAR = 2                         # saved memories named beside a note of the list
FIELDS = frozenset({'group', 'disposition', 'reason'}) | tidy.ITEM_EXTRA
CHOICES = ('rejected', 'superseded', 'kept_provisional')
REASONS = {'rejected': 'Not worth keeping.', 'superseded': 'The project has this already.', 'kept_provisional': 'Kept as a note.',
           'promote': 'Still matters.', 'propose': 'For the person to decide.'}
SHAPE = ('With "source": "history" send "groups": 1 to 20 of {"group": "<group of the list>", "disposition": "rejected" | "superseded" | '
         '"kept_provisional" | "promote" | "propose"}, a promote or propose with its record as in a pass of this chat\'s own notes. '
         'Nothing was saved.')


HOW = ('Decide them all in one call, no checkpoint and no pass needed: memory_consolidation_disposition with this chat\'s identity, '
       '"operation_id": "<new uuid>", "active_request_ref": <the latest>, "task_fence": <this chat\'s>, "source": "history", "limit": 20, "groups": ['
       '{"group": "<group>", "disposition": "rejected"}, {"group": "<group>", "disposition": "superseded"}, '
       '{"group": "<group>", "disposition": "promote", "promote": {"kind": "step", "summary": "<the fact>"}, "origins": ["<a group that says the same>"]}, '
       '{"group": "<group>", "disposition": "propose", "propose": {"kind": "constraint", "summary": "<the rule>"}}]. At most 10 promote or propose in one '
       'call. Give a group named in "origins" no entry of its own. The reply brings the next groups (next_groups), the active_request_ref for the next '
       'call and the time.')


def now_text(clock=time.time):
    """The person's own time of day, for a chat that was told until when it may work."""
    return time.strftime('%H:%M', time.localtime(clock()))


# ---------------------------------------------------------------------------------------------- the request
def check(control):
    r = control.r
    groups = r.get('groups')
    control.need('items' not in r and type(groups) is list and 1 <= len(groups) <= MOST, 'VALIDATION_ERROR', SHAPE)
    control.v.integer(r.get('limit', MOST), 1, MOST, 'limit')
    seen = set()
    for item in groups:
        control.need(type(item) is dict and {'group', 'disposition'} <= set(item) and not (set(item) - FIELDS), 'VALIDATION_ERROR', SHAPE)
        keys = [item['group'], *(item.get('origins') if type(item.get('origins')) is list else [])]
        control.need(all(type(key) is str and re.fullmatch('(?:[0-9a-f]{2}){8,64}', key) for key in keys) and not (seen & set(keys)) and
                     len(set(keys)) == len(keys), 'VALIDATION_ERROR', 'Each group is named once, as the list names it. Nothing was saved.')
        seen.update(keys)
        choice = item['disposition']
        control.need(type(choice) is str and (choice in CHOICES or choice in tidy.SAVING), 'VALIDATION_ERROR', SHAPE)
        if 'reason' in item:
            control._text(item['reason'], 'reason', 1000)
        if choice in tidy.SAVING:
            control.need(type(item.get('origins', [])) is list, 'VALIDATION_ERROR', SHAPE)
            tidy.check_item(control, {**{k: v for k, v in item.items() if k != 'origins'}, 'origin_key': '0' * 64})
        else:
            control.need(not (set(item) & tidy.ITEM_EXTRA), 'VALIDATION_ERROR', '"promote", "propose" and "origins" belong to a group '
                         'whose disposition is promote or propose. Nothing was saved.')
    control.need(sum(item['disposition'] in tidy.SAVING for item in groups) <= MOST_SAVED, 'VALIDATION_ERROR', 'At most 10 promote or propose in one '
                 'call: send the others with the next groups. Nothing was saved.')
    control.need(len(seen) <= MOST, 'VALIDATION_ERROR', 'At most 20 groups in one call, those named in "origins" too. Nothing was saved.')


def _step(control, name):
    return str(uuid.uuid5(uuid.UUID(control.r['operation_id']), 'sort-history-' + name))


def _call(control, operation, name, **fields):
    checkpoints = control.v.load_module('pm830_sort_inner', 'memory_v62_checkpoint.py')
    if name:
        fields['operation_id'] = _step(control, name)
    return checkpoints.inner_call(control, operation, **fields)


def _stopped(control, step, reply, begun):
    error = reply.get('error') or {}
    text = str(error.get('message') or 'no reason given')[:400]
    control.f.fail(error.get('code') or 'CONSOLIDATION_PROMOTION_FAILED', 'Sorting these notes stopped at the step "' + step + '" (' + text + '). ' + (
        'Send the identical call again, with the same operation_id: it finishes what was begun and makes nothing twice.' if begun else
        'Nothing was decided and the notes are still in the list.'), sorting_step=step, step_error=error.get('code'))


# ---------------------------------------------------------------------------------------------- the round
def run(control, response):
    c, r = control.c, control.r
    if 'deadline_ms' not in r:
        c.deadline = max(c.deadline, time.monotonic() + SECONDS)
    remember = control.v.load_module('pm810_remember', 'memory_v810_remember.py')
    groups = r['groups']
    named = [key for item in groups for key in (item['group'], *item.get('origins', []))]
    known = catch_up.texts(str(c.directory), named, core=c)
    control.need(known is not None, 'CONSOLIDATION_DISABLED', 'The list of earlier notes is not ready. Nothing was saved.')
    reference, _, _, task = remember.request_now(control)
    sent = r['active_request_ref']
    again = _receipt(control, 'checkpoint_task', 'note')
    control.need(again or sent == reference, 'STALE_REQUEST', 'active_request_ref is not the current request reference. Use the one from the '
                 'latest reply. Nothing was saved.')
    unknown = [key for key in named if key not in known]
    control.need(not unknown, 'VALIDATION_ERROR', 'No such group in the list: ' + ', '.join(key[:12] for key in unknown[:5]) + '. Read the list '
                 'again. Nothing was saved.')
    over = [] if again else [key for key in named if not known[key]['waits']]          # dealt with meanwhile, by another chat
    items = [item for item in groups if item['group'] not in over]
    left = _within_review(control, items) if not again else set()
    done, fence = None, r.get('task_fence')
    if items:
        fence = _fence(control, task)
        control.need(again or not task['baseline_required'], 'CONTEXT_REQUIRED', 'Call memory_prepare_context once first: it brings the rules '
                     'that always apply, which decide what is worth keeping. Nothing was saved.')
        done = _sorted(control, items, known, over, left, sent, fence)           # as it was sent: the same call again is the same
        reference = done['reference']
    out = control.f._outcomes(copy.deepcopy(response))
    out.update(status='earlier_notes_sorted', same_request_retry_safe=True, continuity_committed=bool(items), durable_committed=bool(done and done['records']))
    data = out['data']
    data.update(source='history', active_request_ref=copy.deepcopy(reference), task_run_id=r['task_run_id'], context_generation=r['context_generation'],
                records=(done or {}).get('records') or [], counts=(done or {}).get('counts') or {}, summary=(done or {}).get('summary') or 'Nothing to do.',
                time=now_text(lambda: c.now() / 1000), mutation_ready=False, external_action_authorized=False,
                durable_promotion=bool(done and done['records']), current_input_confirmed=False)
    if fence:
        data['task_fence'] = fence
    if over:
        data['passed_over'] = {'groups': over, 'note': 'Dealt with meanwhile: these left the list before this call.'}
    if left:
        data['left_for_later'] = {'groups': sorted(left), 'note': 'The Review of the person is full. These stay in the list and can be proposed once '
                                  'the person has reviewed some.'}
    data.update(page(control, r.get('limit', MOST)))
    limit = getattr(control, 'limit', 65536)
    while data['next_groups'] and len(control.v.canonical(out).encode()) > limit:
        data['next_groups'].pop()
    control.output, control.committed = out, True
    return response


def _receipt(control, operation, name):
    """What an inner call of this very operation saved before, or None."""
    c = control.c
    with c.connection(plane='continuity', maintenance=True) as conn:
        c._assert_continuity(conn)
        row = conn.execute('SELECT result_json FROM pm_continuity_receipts WHERE owner_key=? AND operation_id=? AND operation_type=?',
                           (control.f._owner(), _step(control, name), operation)).fetchone()
    return row is not None


def _within_review(control, items):
    """The groups whose proposal the person's Review has no room for now."""
    asked = [item['group'] for item in items if item['disposition'] == 'propose']
    if not asked:
        return set()
    with control.c.connection(maintenance=True) as conn:
        room = max(0, tidy.proposals_max(control) - tidy.proposals_waiting(conn))
    return set(asked[room:])


def _fence(control, task):
    """The fence of this chat's own lease. A claim ends what the chat had prepared, and a call can prove the current request
    for one preparation only, the one its saves need: so the claim is the chat's, once, before it prepares."""
    with control.c.connection(maintenance=True) as conn:
        row = conn.execute('SELECT * FROM pm_leases WHERE task_id=?', (task['task_id'],)).fetchone()
    if row is not None and row['fence'] and row['owner_task_run_id'] == control.r['task_run_id']:
        return row['fence']
    control.f.fail('TASK_LEASE_REQUIRED', 'Sorting needs this chat\'s lease on its task. Claim it once: memory_task_lease with "action": "claim", '
                   '"task_id": "' + task['task_id'] + '", "expected_fence": ' + str(row['fence'] if row is not None else 0) + ', '
                   '"expected_owner_task_run_id": ' + ('"' + row['owner_task_run_id'] + '"' if row is not None and row['owner_task_run_id'] else 'null') +
                   '. Then call memory_prepare_context once with its task_fence and send this call again. Nothing was saved.')


def _sorted(control, items, known, over, left, reference, fence):
    lists = {field: [] for field in catch_up.FIELDS}
    place = {}
    for item in items:
        for key in (item['group'], *[k for k in item.get('origins', []) if k not in over]):
            field = known[key]['field']
            place[key] = (field, len(lists[field]))
            lists[field].append(known[key]['text'])
    count = len(place)
    note = _call(control, 'checkpoint_task', 'note', active_request_ref=reference, payload={
        'payload_version': 3, 'objective': 'Sort the notes of earlier chats of this project.', 'current_subtask': str(count) + ' notes of the list, word for word.',
        'exact_next_action': 'Go on with the next notes of the list.', 'last_completed': 'Read ' + str(count) + ' notes of the list.',
        **{field: texts for field, texts in lists.items() if texts}})
    if not note.get('ok'):
        _stopped(control, 'checkpoint', note, False)
    checkpoint = note['data']['checkpoint_id'], note['data']['payload_sha256']
    from memory_v65_consolidation_store import prepare
    origin = prepare(control, *checkpoint)['origin']['items']
    keys = {}
    for field, texts in lists.items():
        found = [x['origin_key'] for x in origin if x['field'] == field]
        control.need(len(found) == len(texts), 'CHECKPOINT_READBACK_FAILED', 'The notes did not read back as they were written. Send them in a '
                     'new call, without the two that say the same word for word.')
        keys[field] = found
    own = [x['origin_key'] for x in origin if x['field'] not in lists]            # the checkpoint's own line on what was done
    at = lambda key: keys[place[key][0]][place[key][1]]  # noqa: E731
    begun = _call(control, 'consolidation_begin', 'begin', active_request_ref=reference, task_fence=fence, origins=[
        {'checkpoint_id': checkpoint[0], 'payload_sha256': checkpoint[1], 'origin_keys': [x['origin_key'] for x in origin]}])
    if not begun.get('ok'):
        _stopped(control, 'begin', begun, False)
    choices = sorted((_choice(item, item['group'] in left, checkpoint, at, over) for item in items),
                     key=lambda x: x['disposition'] not in tidy.SAVING)          # what is saved goes first, in one save
    # what an own line, or a group another record takes along, becomes is decided by its record; the rest here
    choices += [dict(zip(('checkpoint_id', 'payload_sha256'), checkpoint), origin_key=key, expected_revision=0, disposition='kept_provisional',
                     reason='The sorting\'s own line.') for key in own]
    records = []
    for number in range(0, len(choices), 10):
        reply = _call(control, 'consolidation_disposition', 'decide-' + str(number // 10), active_request_ref=reference, task_fence=fence,
                      items=choices[number:number + 10])
        if not reply.get('ok'):
            _stopped(control, 'decide', reply, True)
        reference = reply['data']['active_request_ref']
        records += [{k: ref.get(k) for k in ('kind', 'id', 'status')} for ref in (reply['data'].get('saved') or {}).get('records') or []]
        full = {x['origin_key'] for x in reply['data'].get('items') or [] if x.get('waiting')}
        if full:                                         # the Review filled up while this call ran
            kept = _call(control, 'consolidation_disposition', 'later-' + str(number // 10), active_request_ref=reference, task_fence=fence, items=[
                dict(zip(('checkpoint_id', 'payload_sha256'), checkpoint), origin_key=key, expected_revision=0, disposition='kept_provisional',
                     reason='The Review of the person is full.') for key in sorted(full)])
            if not kept.get('ok'):
                _stopped(control, 'decide', kept, True)
            left |= {key for key in place if at(key) in full}
    ended = _call(control, 'consolidation_end', 'end', active_request_ref=reference, task_fence=fence, pass_id=begun['data']['pass_id'], disposition='done',
                  reason='Every note of this call is decided.')
    if not ended.get('ok'):
        _stopped(control, 'end', ended, True)
    return {'reference': ended['data'].get('active_request_ref') or reference, 'records': records, 'counts': ended['data'].get('counts'),
            'summary': ended['data'].get('summary')}


def _choice(item, later, checkpoint, at, over):
    choice = 'kept_provisional' if later else item['disposition']
    out = {'checkpoint_id': checkpoint[0], 'payload_sha256': checkpoint[1], 'origin_key': at(item['group']), 'expected_revision': 0, 'disposition': choice,
           'reason': 'The Review of the person is full.' if later else item.get('reason') or REASONS[choice]}
    if choice in tidy.SAVING:
        out[choice] = item[choice]
        same = [at(key) for key in item.get('origins', []) if key not in over]
        if same:
            out['origins'] = same
    return out


# ---------------------------------------------------------------------------------------------- the next page
def page(control, limit):
    """The next groups of the list, each with the saved memories closest to it in meaning."""
    c = control.c
    with c.connection(maintenance=True) as conn:
        waiting = tidy.proposals_waiting(conn)
    most = tidy.proposals_max(control)
    found = catch_up.feed(str(c.directory), limit, fields=catch_up.FIELDS[1:] if waiting >= most else catch_up.FIELDS, core=c)
    groups = found['items']
    with contextlib.suppress(Exception):               # a help for the eye: the list serves without it
        near = catch_up.near_records(c, str(c.directory), [item['group'] for item in groups], NEAR)
        for item in groups:
            if near.get(item['group']):
                item['saved_already'] = near[item['group']]
    return {'next_groups': groups, 'notes_waiting': found.get('notes_waiting'),
            'review': {'proposals_waiting': waiting, 'proposals_max': most, 'room': max(0, most - waiting)}}
