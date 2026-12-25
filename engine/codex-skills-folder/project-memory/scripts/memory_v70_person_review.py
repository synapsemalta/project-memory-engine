# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.0: the person reviews their memory in the control panel. 8.1: and changes any of it.

On decisions and rules (constraints):
- accept: a proposed one becomes accepted, so it always applies;
- decline: a proposed one is rejected;
- retire: one that applies stops applying (status deleted, with the person's reason). Its history
  stays.
On every kind of memory (decision, constraint, step, task, artifact), 8.1:
- delete: it stops being used at once (searches, the memory added to messages, the always-apply rules, INDEX.md).
  The new version says what it was, so restore can bring it back with the status and authority it had;
- restore: a memory the person deleted or retired comes back;
- edit: new words. The words before stay in its history; an accepted decision or rule stays accepted, the click is
  the person's approval of the new words;
- done, reopen: tasks;
- undo: the person's last click on a memory, whatever it was: it is again what it was before that click;
- erase (erase(), below): the words of a deleted memory are gone for good. A version without words stays, so that ids,
  counts and receipts still add up.
What the person asked for (a request: a task with the authority user_intent) is not a memory and never changes here.

A click in the panel is the person's approval: attributed to the computer account's user and to the
panel session, method control_panel. Only the control panel calls review(), in-process, with its
own session. It is not an API-2 operation: the MCP servers and the CLI have no route to it and
nothing a model sends can reach it (a model can only propose; test_v700_person_review checks the
routes). Every write rule that applies to a save still applies: the write gate (a memory moved out
of this computer, or one from another computer, never saves), the copied-store refusal, the checks
every API-2 write makes first (no paired restore or migration left unfinished), and an exact
compare-and-set on the version and content the person saw. One transaction writes the new version
with its approval, the change event, a receipt (operation_type person_review), the search-vector job
and the INDEX refresh. The same operation_id gives the same result again.
"""
from __future__ import annotations

import copy
import json
import re
import time
import uuid

OPERATION = 'person_review'
KNOWLEDGE = ('decision', 'constraint')
KINDS = KNOWLEDGE + ('step', 'task', 'artifact')
# which kinds an action is for
ACTIONS = {'accept': KNOWLEDGE, 'decline': KNOWLEDGE, 'retire': KNOWLEDGE, 'delete': KINDS, 'restore': KINDS, 'edit': KINDS,
           'done': ('task',), 'reopen': ('task',), 'undo': KINDS}
# the fields the person's words go into: the short line, and the longer text under it
WORDS = {'decision': ('summary', 'body'), 'constraint': ('summary', 'body'), 'step': ('summary', 'details'),
         'task': ('summary', 'next_action'), 'artifact': ('description', None)}
DONE = ('done', 'completed', 'complete', 'closed', 'finished', 'resolved')
SUMMARY_MAX, TEXT_MAX = 4000, 60000
ERASED = '(erased)'                # what stands where the words were
SWEEP = 'pm_erase_sweep_due'       # meta: words were erased and the store's file still has to be written anew
KEPT_DAYS = 30                     # how long a deleted memory waits before its words are erased by themselves
OPERATIVE = ('accepted', 'legacy_operative')
ENDED = ('deleted', 'superseded', 'retired', 'rejected')
DEFAULT_REASON = 'Retired by the person in the control panel.'
DELETE_REASON = 'Deleted by the person in the control panel.'
EVENT = {'accept': 'accepted', 'decline': 'rejected', 'retire': 'deleted', 'delete': 'deleted', 'restore': 'updated', 'edit': 'updated',
         'done': 'updated', 'reopen': 'updated', 'undo': 'updated'}


class ReviewError(Exception):
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details


def need(condition, code, message, **details):
    if not condition:
        raise ReviewError(code, message, **details)


def prepare_core(V, L, db_path, *, seconds=20.0, clock=None):
    """A core with the storage contract an API-2 call sets up (like Foundation._internal_core)."""
    core = V.Core(L, str(db_path), None, clock=clock) if clock else V.Core(L, str(db_path), None)
    core._supported_durable_schema = 8
    core._supported_continuity_schema = 3
    core._writer_protocol = 2
    core.pm65_recovery_internal = True
    core.request = {}
    core.deadline = time.monotonic() + seconds
    return core


def _session(value):
    need(isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9-]{8,64}', value or ''), 'VALIDATION_ERROR',
         'A control panel session is required.')
    return value


def _words(kind, content):
    """The person's new words, checked: {'summary': ..., 'text': ... or None}."""
    need(isinstance(content, dict) and set(content) <= {'summary', 'text'} and isinstance(content.get('summary'), str),
         'VALIDATION_ERROR', 'Type the new words first.')
    summary, text = content['summary'].strip(), content.get('text')
    need(summary, 'VALIDATION_ERROR', 'A memory needs at least a few words. To take it away, delete it.')
    need(len(summary) <= SUMMARY_MAX, 'VALIDATION_ERROR', 'Keep it under 4,000 characters.')
    need(text is None or isinstance(text, str) and len(text) <= TEXT_MAX, 'VALIDATION_ERROR', 'That text is too long to keep.')
    need(text is None or WORDS[kind][1] is not None, 'VALIDATION_ERROR', 'This kind of memory has no longer text.')
    return {'summary': summary, 'text': None if text is None else text.strip()}


def _request(kind, record_id, expected_version, expected_sha256, action, reason, operation_id, project_id, store_epoch, content=None):
    need(kind in KINDS, 'VALIDATION_ERROR', 'That kind of memory can’t be changed here.')
    need(action in ACTIONS, 'VALIDATION_ERROR', 'Unknown review action.')
    need(kind in ACTIONS[action], 'VALIDATION_ERROR', 'That can’t be done with this kind of memory.')
    need(isinstance(record_id, str) and 0 < len(record_id) <= 128 and not any(ord(c) < 32 for c in record_id),
         'VALIDATION_ERROR', 'Invalid record ID.')
    need(type(expected_version) is int and 1 <= expected_version < 2 ** 53, 'VALIDATION_ERROR', 'Invalid record version.')
    need(isinstance(expected_sha256, str) and re.fullmatch(r'[0-9a-f]{64}', expected_sha256), 'VALIDATION_ERROR',
         'Invalid record content hash.')
    try:
        need(str(uuid.UUID(operation_id)) == operation_id, 'VALIDATION_ERROR', 'Invalid operation ID.')
    except (TypeError, ValueError, AttributeError):
        raise ReviewError('VALIDATION_ERROR', 'Invalid operation ID.')
    for name, value in (('project_id', project_id), ('store_epoch', store_epoch)):
        need(isinstance(value, str) and 0 < len(value) <= 128, 'VALIDATION_ERROR', 'Invalid ' + name + '.')
    if action in ('retire', 'delete'):
        reason = (reason or '').strip() or (DEFAULT_REASON if action == 'retire' else DELETE_REASON)
        need(len(reason) <= 500, 'VALIDATION_ERROR', 'Keep the reason under 500 characters.')
    else:
        need(not reason, 'VALIDATION_ERROR', 'Only retiring or deleting takes a reason.')
        reason = None
    out = {'kind': kind, 'record_id': record_id, 'expected_version': expected_version, 'expected_sha256': expected_sha256,
           'action': action, 'reason': reason, 'operation_id': operation_id, 'project_id': project_id,
           'store_epoch': store_epoch}
    if action == 'edit':
        out['content'] = _words(kind, content)
    else:
        need(content is None, 'VALIDATION_ERROR', 'Only an edit takes new words.')
    return out


def _before(V, conn, kind, record_id, old):
    """What a deleted memory was: the status and authority its deletion noted, else those of its last version in use."""
    kept = ((old.get('provenance') or {}).get('review') or {}).get('before')
    if isinstance(kept, dict) and isinstance(kept.get('status'), str) and isinstance(kept.get('authority'), str):
        return kept['status'], kept['authority']
    for row in conn.execute('SELECT payload_json FROM pm_versions WHERE kind=? AND record_id=? ORDER BY version DESC', (kind, record_id)):
        payload = json.loads(row['payload_json'])
        if payload.get('status') not in ENDED:
            return payload['status'], payload['authority']
    raise ReviewError('NOT_RESTORABLE', 'Its earlier version is not in this memory any more, so it can’t be put back.')


def _edited(core, kind, content, words):
    """The content with the person's new words. When the longer text only repeated the short line, it follows it."""
    first, second = WORDS[kind]
    words = core._redact_value(words)          # a password or key typed here is blanked, as in every save
    new, old_line = copy.deepcopy(content), content.get(first)
    new[first] = words['summary']
    if second is not None:
        if words['text'] is not None:
            new[second] = words['text']
        if kind in KNOWLEDGE and (not str(new.get(second) or '').strip() or (words['text'] is None and content.get(second) == old_line)):
            new[second] = words['summary']     # a decision or rule always has both
    need(new != content, 'NOT_CHANGED', 'Those are the words it has already.')
    return new


def _mirrors(core, V):
    """The older tables INDEX.md and the command line read, for the person's changes. A deleted memory leaves them (a step
    keeps its line in the session's list, without its words); a step that comes back or gets new words is updated in place,
    in the session it was made in, which a save from a chat would take from its own task."""
    if getattr(core, '_person_mirror', False):
        return
    core._person_mirror, plain = True, core._mirror

    def mirror(conn, payload):
        kind, ref, content = payload['kind'], payload['id'], payload['content']
        if kind not in V.LEGACY:
            return
        table, key = V.LEGACY[kind]
        if kind == 'step':
            gone = payload['status'] == 'deleted'
            tags = content.get('tags', '')
            conn.execute('UPDATE steps SET summary=?,details=?,tags=? WHERE step_id=?',
                         ('(deleted)' if gone else content['summary'], '' if gone else content.get('details', ''),
                          '' if gone else tags if isinstance(tags, str) else V.canonical(tags), ref))
        elif payload['status'] == 'deleted':
            conn.execute('DELETE FROM ' + table + ' WHERE ' + key + '=?', (ref,))
        else:
            plain(conn, payload)
    core._mirror = mirror


_FOUNDATIONS = {}            # the engine's API-2 foundation module, loaded once per engine


def _ready(core, V, conn, meta, project_id, store_epoch):
    """The checks every API-2 write makes first (memory_v62 Foundation._store_check), in this
    transaction: no paired restore or migration left unfinished, the request foundation prepared,
    the same project and store epoch. A store being restored or updated never takes a review."""
    module = _FOUNDATIONS.get(id(V))
    if module is None:
        module = _FOUNDATIONS[id(V)] = V.load_module('pm62_foundation', 'memory_v62.py')
    foundation = module.Foundation(core, vars(V))
    foundation.request = {'project_id': project_id, 'store_epoch': store_epoch}
    try:
        foundation._store_check(conn, meta=meta)
    except V.PMError as error:
        if error.code in ('SCOPE_MISMATCH', 'EPOCH_CHANGED'):
            raise ReviewError(error.code, 'This memory was restored or moved since the panel read it. Reload the page.')
        raise ReviewError(error.code if error.code in ('RECOVERY_REQUIRED', 'MIGRATION_REQUIRED') else 'RECOVERY_REQUIRED',
                          'This project’s memory is in the middle of a restore or an update, so nothing was changed. '
                          'Finish that in Project Memory Setup (Diagnostics), then try again.')


def _replayed(V, row, request_sha):
    need(row['operation_type'] == OPERATION and row['request_sha256'] == request_sha, 'IDEMPOTENCY_KEY_REUSE',
         'This click was already used for a different change.')
    result = V.strict_loads(row['result_json']) if hasattr(V, 'strict_loads') else __import__('json').loads(row['result_json'])
    result['replayed'] = True
    return result


def review(core, V, *, kind, record_id, expected_version, expected_sha256, action, operation_id, project_id,
           store_epoch, session, actor, reason=None, content=None):
    """Apply one click. `content` ({'summary', 'text'}) goes with an edit only. Returns {'receipt_id', 'record',
    'replayed'}; raises ReviewError."""
    request = _request(kind, record_id, expected_version, expected_sha256, action, reason, operation_id,
                       project_id, store_epoch, content)
    session = _session(session)
    need(isinstance(actor, str) and 0 < len(actor.strip()) <= 128, 'VALIDATION_ERROR', 'Who approved is unknown.')
    owner = {'host_session_key': 'panel:' + session, 'agent_id': 'person'}
    core.request = dict(owner, project_id=project_id, store_epoch=store_epoch, operation_id=operation_id, task_run_id=None)
    owner_key = V.digest(owner)
    request_sha = V.digest({'operation': OPERATION, 'request': request})
    with core.connection(maintenance=True) as conn:
        row = conn.execute('SELECT * FROM pm_commits WHERE owner_key=? AND operation_id=?', (owner_key, operation_id)).fetchone()
        if row is not None:
            return _replayed(V, row, request_sha)
    attestation = {'approved': True, 'actor': actor.strip(), 'source_ref': 'control-panel:' + session + ':' + operation_id,
                   'method': 'control_panel', 'action': action}
    with core.connection(write=True, semantic=True, maintenance=True, publish_unchanged=False) as conn:
        meta = V.metadata(conn)
        need(meta.get('schema_version') == '8', 'RECOVERY_REQUIRED', 'Update this project in Project Memory Setup first.')
        if meta.get('pm_store_path') != core.db:
            text = V.load_module('pm67_location', 'memory_v67_location.py').COPIED_TEXT
            raise ReviewError('SCOPE_MISMATCH', text, reason='memory_copied')
        need(meta.get('pm_project_id') == project_id, 'SCOPE_MISMATCH', 'This is not the project the panel showed.')
        need(meta.get('pm_store_epoch') == store_epoch, 'EPOCH_CHANGED',
             'This memory was restored or moved since the panel read it. Reload the page.')
        _ready(core, V, conn, meta, project_id, store_epoch)
        row = conn.execute('SELECT * FROM pm_commits WHERE owner_key=? AND operation_id=?', (owner_key, operation_id)).fetchone()
        if row is not None:
            return _replayed(V, row, request_sha)
        head, old = core._head(conn, kind, record_id)
        need(head is not None and old is not None, 'NOT_FOUND', 'That memory is not in this project any more.')
        need(head['current_version'] == expected_version and head['payload_sha256'] == expected_sha256, 'STALE_RECORD',
             'This memory changed since the panel showed it. Reload to see the current version.',
             current_version=head['current_version'])
        status, authority = old['status'], old['authority']
        need(authority != 'user_intent', 'NOT_A_MEMORY', 'That is something you asked for, not a memory.')
        new_content = None
        if action == 'delete':
            need(status != 'deleted', 'ALREADY_DELETED', 'It is deleted already.', status=status)
            new_status, new_authority = 'deleted', 'provisional' if kind in KNOWLEDGE else authority
        elif action == 'restore':
            need(status == 'deleted', 'NOT_DELETED', 'It is not deleted.', status=status)
            need(not ((old.get('provenance') or {}).get('review') or {}).get('erased'), 'NOT_RESTORABLE', 'Its words were erased for good.')
            new_status, new_authority = _before(V, conn, kind, record_id, old)
        elif action == 'undo':
            clicked = (old.get('provenance') or {}).get('review') or {}
            row = conn.execute('SELECT payload_json FROM pm_versions WHERE kind=? AND record_id=? AND version=?',
                               (kind, record_id, old['version'] - 1)).fetchone()
            need(clicked.get('method') == 'control_panel' and not clicked.get('erased') and row is not None, 'NOTHING_TO_UNDO',
                 'The last change to it was not made here, so there is nothing to undo.')
            earlier = json.loads(row['payload_json'])
            new_status, new_authority, new_content = earlier['status'], earlier['authority'], earlier['content']
        elif action == 'edit':
            need(status not in ENDED, 'NOT_OPERATIVE', 'It is not in use any more, so its words can’t be changed.', status=status)
            new_status, new_authority = status, authority
            new_content = _edited(core, kind, old['content'], request['content'])
        elif action in ('done', 'reopen'):
            need(status not in ENDED, 'NOT_OPERATIVE', 'It is not in use any more.', status=status)
            need((str(status).lower() in DONE) == (action == 'reopen'), 'NOT_CHANGED',
                 'It is done already.' if action == 'done' else 'It is open already.', status=status)
            new_status, new_authority = 'done' if action == 'done' else 'open', authority
            if isinstance(old['content'].get('status'), str):
                new_content = dict(old['content'], status=new_status)
        elif action in ('accept', 'decline'):
            need(status == 'proposed', 'NOT_PROPOSED', 'Only a proposed decision or rule can be accepted or declined.',
                 status=status)
            new_status = 'accepted' if action == 'accept' else 'rejected'
            new_authority = 'accepted' if action == 'accept' else 'provisional'
        else:
            need(authority in OPERATIVE and status not in ENDED, 'NOT_OPERATIVE',
                 'Only a decision or rule that applies can be retired.', status=status)
            new_status, new_authority = 'deleted', 'provisional'
        payload = copy.deepcopy(old)
        payload.pop('reason', None)
        payload.update(version=old['version'] + 1, status=new_status, authority=new_authority, supersedes=[],
                       created_at=core._timestamp())
        provenance = copy.deepcopy(old.get('provenance') or {})
        for key in ('approval_attestation', 'superseded_by', 'progress_observation'):
            provenance.pop(key, None)
        provenance.update(trust='adapter_attested', acceptance='attested', approval_attestation=attestation,
                          review={'method': 'control_panel', 'action': action})
        if action in ('delete', 'retire'):
            provenance['review']['before'] = {'status': status, 'authority': authority}
        elif new_status == 'deleted':          # putting it back was undone: it is in Recently deleted again
            provenance['review'].update(action='delete', before={'status': status, 'authority': authority})
        payload['provenance'] = provenance
        if new_content is not None:
            payload['content'] = new_content
        if action in ('retire', 'delete'):
            payload['reason'] = request['reason']
        if action != 'retire':                 # a retired decision keeps its line in INDEX.md, as before 8.1
            _mirrors(core, V)
        conn.pm_authorized = True
        core._clock_check(conn)
        receipt = 'RCPT-' + str(uuid.uuid4())
        validation = {'project_id': project_id, 'owner': owner_key, 'person_review': True, 'approval': attestation,
                      'before': {'version': head['current_version'], 'payload_sha256': head['payload_sha256'],
                                 'status': status, 'authority': authority}}
        core._insert(conn, 'pm_commits', {'receipt_id': receipt, 'owner_key': owner_key, 'operation_id': operation_id,
            'operation_type': OPERATION, 'task_run_id': None, 'store_epoch': store_epoch, 'request_sha256': request_sha,
            'context_id': None, 'validation_manifest_json': V.canonical(validation), 'result_json': V.canonical({}),
            'committed_at_ms': core.now()})
        author = dict(owner, task_run_id=None)
        sha = core._write_version(conn, payload, author, operation_id)
        impact = bool(core._required_candidate(payload) or core._required_candidate(old))
        core._event(conn, receipt, 0, 'deleted' if new_status == 'deleted' else EVENT[action], kind, record_id, payload['version'], old['scope'], payload['scope'],
                    impact, {'reason': payload.get('reason'), 'review': 'control_panel', 'click': action, 'actor': attestation['actor']})
        jobs = []
        if new_status != 'deleted':
            disabled = core.embedding_config['mode'] == 'off' or (core.interface.get('jobs') or {}).get('enabled', True) is False
            text = core._embedding_input(payload)
            target = {'kind': kind, 'id': record_id, 'version': payload['version'],
                      'input_sha256': V.digest(text.encode()), 'provider': core._provider_identity()}
            jobs.append(core._enqueue(conn, receipt, 'embedding', target, {'text': text},
                                      state='blocked' if disabled else 'queued'))
        core.L._mark_index_dirty(conn, 'v7.0:person_review')
        jobs.append(core._enqueue(conn, receipt, 'projection_refresh', {'target': 'INDEX.md'},
                                  {'revision': core.L._index_projection_state(conn)['source_revision']}))
        result = {'receipt_id': receipt, 'operation_id': operation_id, 'replayed': False, 'job_ids': jobs,
                  'record': {'kind': kind, 'id': record_id, 'version': payload['version'], 'status': new_status,
                             'authority': new_authority, 'payload_sha256': sha, 'required': core._required_candidate(payload)}}
        conn.execute('UPDATE pm_commits SET result_json=? WHERE receipt_id=?', (V.canonical(result), receipt))
    return result


# ---------------------------------------------------------------- 8.1: erasing a deleted memory's words for good
def _strings(value, out):
    if isinstance(value, str):
        if len(value.strip()) >= 4:
            out.add(value)
    elif isinstance(value, dict):
        for item in value.values():
            _strings(item, out)
    elif isinstance(value, list):
        for item in value:
            _strings(item, out)
    return out


def _scrub(value, words):
    """The same value with every one of `words` blanked, also where it sits as text inside text (a job's input is a
    memory written as JSON, so its quotes and line ends are escaped there)."""
    if isinstance(value, str):
        for word in words:
            for form in (word, json.dumps(word, ensure_ascii=False)[1:-1]):
                if form in value:
                    value = value.replace(form, ERASED)
        return value
    if isinstance(value, dict):
        return {key: _scrub(item, words) for key, item in value.items()}
    if isinstance(value, list):
        return [_scrub(item, words) for item in value]
    return value


def _scrub_receipt(manifest, words, kind, record_id):
    """A save's receipt without this memory's words: the text its search vector is made from goes whole, and a sentence of
    it that stands anywhere else is blanked. Single words stay, because an id, a name or a hash is one too: the checks of
    that save, of its request and of the tidy-up pass it came from read those. The texts of the other memories that were
    saved with it are theirs."""
    pins = manifest.pop('expected_jobs', None) if isinstance(manifest, dict) else None
    manifest = _scrub(manifest, [word for word in words if re.search(r'\s', word)])
    if pins is not None:
        for pin in pins:
            target = pin.get('target') or {}
            if pin.get('kind') == 'embedding' and (target.get('kind'), target.get('id')) == (kind, record_id):
                pin['payload'] = {'text': ERASED}
        manifest['expected_jobs'] = pins
    return manifest


def _blank(kind, content):
    """The fields a memory of this kind must have, without its words."""
    keep = {'decision': ('summary', 'body'), 'constraint': ('summary', 'body'), 'step': ('summary',), 'task': ('summary',),
            'artifact': ('path',)}[kind]
    out = {field: ERASED for field in keep}
    if kind == 'step' and isinstance(content.get('type'), str):
        out['type'] = content['type']
    return out


def erased(payload):
    return bool(((payload.get('provenance') or {}).get('review') or {}).get('erased'))


def erase(core, V, *, kind, record_id, project_id, store_epoch, session, actor, by='control_panel'):
    """The words of a DELETED memory are gone for good: every version it had, the word index, its search vectors, the job
    texts and receipts of the saves that made and changed it, in one transaction, with the freed space overwritten.
    What stays: its id, kind, dates, statuses and who approved it. What is not touched, because it is something else
    that happens to say the same: what the person asked for (requests), checkpoint notes, the kept chats, other
    memories, and the backup copies of the store until new ones replace them. Returns {'erased', 'already', 'receipt_id'}."""
    need(kind in KINDS and isinstance(record_id, str) and 0 < len(record_id) <= 128, 'VALIDATION_ERROR', 'Invalid record ID.')
    session = _session(session)
    owner = {'host_session_key': 'panel:' + session, 'agent_id': 'person'}
    operation_id = str(uuid.uuid4())
    core.request = dict(owner, project_id=project_id, store_epoch=store_epoch, operation_id=operation_id, task_run_id=None)
    with core.connection(write=True, semantic=True, maintenance=True, publish_unchanged=False) as conn:
        meta = V.metadata(conn)
        need(meta.get('schema_version') == '8', 'RECOVERY_REQUIRED', 'Update this project in Project Memory Setup first.')
        if meta.get('pm_store_path') != core.db:
            raise ReviewError('SCOPE_MISMATCH', V.load_module('pm67_location', 'memory_v67_location.py').COPIED_TEXT, reason='memory_copied')
        need(meta.get('pm_project_id') == project_id, 'SCOPE_MISMATCH', 'This is not the project the panel showed.')
        need(meta.get('pm_store_epoch') == store_epoch, 'EPOCH_CHANGED', 'This memory was restored or moved since the panel read it. Reload the page.')
        _ready(core, V, conn, meta, project_id, store_epoch)
        head, old = core._head(conn, kind, record_id)
        need(head is not None and old is not None, 'NOT_FOUND', 'That memory is not in this project any more.')
        need(old['authority'] != 'user_intent', 'NOT_A_MEMORY', 'That is something you asked for, not a memory.')
        need(old['status'] == 'deleted', 'NOT_DELETED', 'Delete it first: only a deleted memory can be erased.', status=old['status'])
        if erased(old):
            return {'erased': False, 'already': True, 'receipt_id': None}
        conn.execute('PRAGMA secure_delete=ON')
        _mirrors(core, V)
        conn.pm_authorized = True
        core._clock_check(conn)
        rows = [dict(r) for r in conn.execute('SELECT version,payload_json FROM pm_versions WHERE kind=? AND record_id=? ORDER BY version',
                                              (kind, record_id))]
        words, last = set(), rows[-1]['version']
        for row in rows:
            payload = json.loads(row['payload_json'])
            for part in ('content', 'evidence_refs', 'legacy', 'reason'):
                _strings(payload.get(part), words)
        words -= {ERASED, DELETE_REASON, DEFAULT_REASON, 'done', 'open', 'pending', 'note'}
        words = sorted(words, key=len, reverse=True)       # the longest first: a line inside a longer text goes with it
        sha = None
        for row in rows:
            payload = json.loads(row['payload_json'])
            provenance = payload.get('provenance') or {}
            payload.update(content=_blank(kind, payload.get('content') or {}), evidence_refs=[],
                           provenance={k: provenance[k] for k in ('trust', 'acceptance', 'approval_attestation', 'review', 'origin')
                                       if k in provenance})
            payload.pop('legacy', None)
            if payload.get('reason') not in (None, DELETE_REASON, DEFAULT_REASON):
                payload['reason'] = ERASED
            if row['version'] == last:
                payload['provenance']['review'] = dict(payload['provenance'].get('review') or {}, erased=True, erased_by=by)
            digest = V.digest(payload)
            conn.execute('UPDATE pm_versions SET payload_json=?,payload_sha256=?,provenance_json=?,evidence_json=? '
                         'WHERE kind=? AND record_id=? AND version=?',
                         (V.canonical(payload), digest, V.canonical(payload['provenance']), '[]', kind, record_id, row['version']))
            if row['version'] == last:
                sha = digest
        conn.execute('UPDATE pm_records SET payload_sha256=? WHERE kind=? AND record_id=?', (sha, kind, record_id))
        core._mirror(conn, dict(old, content=_blank(kind, old['content'])))
        legacy_kind = V.LEGACY.get(kind, (kind, None))[0]
        if V.table_exists(conn, 'mem_fts'):
            conn.execute('DELETE FROM mem_fts WHERE kind IN (?,?) AND ref_id=?', (kind, legacy_kind, record_id))
            conn.execute("INSERT INTO mem_fts(mem_fts) VALUES('optimize')")
        conn.execute('DELETE FROM pm_vectors WHERE kind=? AND record_id=?', (kind, record_id))
        if V.table_exists(conn, 'embeddings'):
            conn.execute('DELETE FROM embeddings WHERE kind IN (?,?) AND ref_id=?', (kind, legacy_kind, record_id))
        receipts = [r[0] for r in conn.execute('SELECT DISTINCT receipt_id FROM pm_changes WHERE kind=? AND record_id=?', (kind, record_id))]
        for receipt in receipts:
            row = conn.execute('SELECT validation_manifest_json,result_json FROM pm_commits WHERE receipt_id=?', (receipt,)).fetchone()
            clean = [V.canonical(_scrub_receipt(json.loads(row[i]), words, kind, record_id)) for i in (0, 1)]
            if clean != [row[0], row[1]]:
                conn.execute('UPDATE pm_commits SET validation_manifest_json=?,result_json=? WHERE receipt_id=?', (*clean, receipt))
            for job in conn.execute("SELECT job_id,target_json,payload_json FROM pm_jobs WHERE receipt_id=? AND kind='embedding'", (receipt,)).fetchall():
                target = json.loads(job['target_json'])
                if target.get('kind') == kind and target.get('id') == record_id:
                    conn.execute('UPDATE pm_jobs SET payload_json=? WHERE job_id=?', (V.canonical({'text': ERASED}), job['job_id']))
        for change in conn.execute('SELECT change_id,event_json FROM pm_changes WHERE kind=? AND record_id=?', (kind, record_id)).fetchall():
            event = json.loads(change['event_json'])
            if event.get('reason') not in (None, DELETE_REASON, DEFAULT_REASON):
                event['reason'] = ERASED
            clean = V.canonical(_scrub_receipt(event, words, kind, record_id))
            if clean != change['event_json']:
                conn.execute('UPDATE pm_changes SET event_json=? WHERE change_id=?', (clean, change['change_id']))
        receipt = 'RCPT-' + str(uuid.uuid4())
        request = {'operation': 'person_erase', 'kind': kind, 'record_id': record_id, 'version': last}
        result = {'receipt_id': receipt, 'operation_id': operation_id, 'erased': True, 'record': {'kind': kind, 'id': record_id, 'version': last}}
        core._insert(conn, 'pm_commits', {'receipt_id': receipt, 'owner_key': V.digest(owner), 'operation_id': operation_id,
            'operation_type': 'person_erase', 'task_run_id': None, 'store_epoch': store_epoch, 'request_sha256': V.digest(request),
            'context_id': None, 'validation_manifest_json': V.canonical({'project_id': project_id, 'person_erase': True, 'by': by}),
            'result_json': V.canonical(result), 'committed_at_ms': core.now()})
        core._event(conn, receipt, 0, 'deleted', kind, record_id, last, old['scope'], old['scope'], False,
                    {'review': 'control_panel', 'click': 'erase', 'actor': str(actor)[:128], 'by': by})
        core.L._mark_index_dirty(conn, 'v8.1:person_erase')
        core._enqueue(conn, receipt, 'projection_refresh', {'target': 'INDEX.md'},
                      {'revision': core.L._index_projection_state(conn)['source_revision']})
        conn.execute("INSERT INTO meta(key,value) VALUES(?,'1') ON CONFLICT(key) DO UPDATE SET value='1'", (SWEEP,))
    return {'erased': True, 'already': False, 'receipt_id': receipt}


def sweep(core, V):
    """After erasing: write the store's file anew, so that nothing of the erased words is left on pages that are free now
    (they stay there, unread, until SQLite needs the space). Under a second for a store of 100 MB. Returns True when done;
    False when a chat is in the store just now: the background chores do it then. Nothing to do also returns True."""
    try:
        with core.connection(maintenance=True) as conn:
            if V.metadata(conn).get(SWEEP) != '1':
                return True
        with core.connection(write=True, maintenance=True) as conn:
            conn.pm_authorized = True
            conn.execute('DELETE FROM meta WHERE key=?', (SWEEP,))
            conn.commit()
            try:
                conn.execute('VACUUM')
                conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
            except Exception:
                conn.execute('BEGIN IMMEDIATE')
                conn.execute("INSERT INTO meta(key,value) VALUES(?,'1') ON CONFLICT(key) DO UPDATE SET value='1'", (SWEEP,))
                conn.commit()
                raise
            finally:
                if not conn.in_transaction:
                    conn.execute('BEGIN IMMEDIATE')
        return True
    except Exception:  # noqa: BLE001 - busy: later
        return False


def due(core, V, *, days=KEPT_DAYS, limit=20):
    """The memories the person deleted in the control panel more than `days` ago whose words are still there."""
    before = core.now() - days * 86400000
    with core.connection(maintenance=True) as conn:
        rows = conn.execute("SELECT r.kind,r.record_id,v.payload_json FROM pm_records r JOIN pm_versions v ON v.kind=r.kind AND "
                            "v.record_id=r.record_id AND v.version=r.current_version WHERE r.status='deleted' AND r.deleted_at_ms<? "
                            "ORDER BY r.deleted_at_ms", (before,)).fetchall()
    out = []
    for row in rows:
        payload = json.loads(row['payload_json'])
        review_ = (payload.get('provenance') or {}).get('review') or {}
        if review_.get('action') == 'delete' and not review_.get('erased'):
            out.append((row['kind'], row['record_id']))
            if len(out) >= limit:
                break
    return out
