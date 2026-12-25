# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.0: what the control panel shows about one project, read from its stores.

Read-only: the engine's own read connections (its storage guard, a read transaction), never a
write, never a task, lease or ticket. Each part is read on its own; a part that fails is reported
in `problems` and the rest still shows. Sizes are bounded (the newest records, checkpoints and
events first). A memory that is not here (copied without Move in, from another computer) is
reported by its state alone; one moved out of this computer is shown read-only; one whose files the
engine can't read at all is reported as unreadable, never raised. record() gives one decision or rule
in full, exactly as chats are given it, for the person to read before accepting it.
7.0.1: the audit trail. Each version names the chat that saved it; a request (kept as the chat put it,
never the person's own words) names the records its saved progress produced; handed() lists the chats
each record was given while Project Memory still keeps the note (every context a save used, and the
rest for a day). Still read-only.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

MAX_NOTES = 2000          # steps, tasks and artifacts (the newest); decisions and rules: all
MAX_REQUESTS = 200
MAX_CHECKPOINTS = 400
MAX_WATCHES = 64
MAX_EVENTS = 3000
MAX_CONTEXTS = 3000        # the newest contexts handed() reads
MAX_HANDED = 12           # chats listed per record (the newest); the total is counted
RECENT_DAYS = 31
DAY_MS = 86400000

APP_OF = {'codex': 'codex', 'claude-code': 'code', 'cowork': 'cowork', 'panel': 'panel', 'cli': 'cli', 'portable': 'cli'}


def app_of(host_session_key):
    """codex, code (Claude Code), cowork, panel (the person, in the control panel) or other."""
    if not isinstance(host_session_key, str):
        return 'other'
    return APP_OF.get(host_session_key.split(':', 1)[0], 'other')


# 7.7.0: a chat's context window as its app reported it. Claude Code's status line reports it (1,000,000 in the 1M
# modes) and Codex reports model_context_window; the Claude Code desktop app runs no status line and neither its hooks
# nor its transcript carry the window, so there it is only guessed. A guess is never used for a percentage.
USUAL_WINDOW = {'codex': 272000, 'code': 200000, 'cowork': 200000}
LARGE_WINDOW = 1000000


def _tokens(value):
    return value if type(value) is int and value > 0 else None


def chat_window(app, state, sample):
    """(window_tokens, window_known, window_basis) for one chat's watch state and its latest sample.
    window_known is True only for a window the app reported: in this reading ('reported') or an earlier one of the
    same chat ('reported_earlier'). Otherwise the window is a guess: 1,000,000 once the chat held more than 200,000
    tokens ('over_200k', no smaller window could hold that), else the app's usual size ('default'); None (with basis
    None) when the chat has no reading at all."""
    state = state if isinstance(state, dict) else {}
    sample = sample if isinstance(sample, dict) else {}
    reported = _tokens(sample.get('window_tokens'))
    if reported:
        return reported, True, 'reported'
    earlier = _tokens((state.get('capacity_baseline') or {}).get('window_tokens')
                      if isinstance(state.get('capacity_baseline'), dict) else None)
    used = _tokens(sample.get('used_tokens'))
    if earlier and not (used and used > earlier):   # a chat holding more than it is no longer in that window
        return earlier, True, 'reported_earlier'
    held = [x for x in (used, _tokens(state.get('claude_compaction_floor'))) if x]
    if not held and sample.get('used_tokens') is None:
        return None, False, None
    if held and max(held) > 200000:
        return max(LARGE_WINDOW, max(held)), False, 'over_200k'
    return USUAL_WINDOW.get(app, 200000), False, 'default'


def short(value, n=10):
    return hashlib.sha256(str(value).encode()).hexdigest()[:n]


def _loads(text, default=None):
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


def _request_trail(content, provenance):
    """A request's own words as the chat recorded them (its objective), and the records its saved
    progress names as produced. Nothing else of the request is shown."""
    request = content.get('request') if isinstance(content.get('request'), dict) else {}
    produced, seen = [], set()
    observation = provenance.get('progress_observation') if isinstance(provenance.get('progress_observation'), dict) else {}
    for obs in observation.get('observations') or []:
        for evidence in (obs.get('evidence') or []) if isinstance(obs, dict) else []:
            for ref in (evidence.get('records') or []) if isinstance(evidence, dict) else []:
                if isinstance(ref, dict) and isinstance(ref.get('id'), str) and (ref.get('kind'), ref['id']) not in seen and len(produced) < 40:
                    seen.add((ref.get('kind'), ref['id']))
                    produced.append({'kind': ref.get('kind'), 'id': ref['id'], 'version': ref.get('version')})
    objective = request.get('objective')
    return {'objective': str(objective)[:600] if isinstance(objective, str) else None, 'produced': produced}


def _ts_ms(text):
    """ISO text (the legacy tables) or milliseconds, to milliseconds; None when unknown."""
    if isinstance(text, (int, float)):
        return int(text)
    if not isinstance(text, str) or not text:
        return None
    from datetime import datetime, timezone
    try:
        value = datetime.fromisoformat(text.replace('Z', '+00:00'))
    except ValueError:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return int(value.timestamp() * 1000)


def _tags(content):
    tags = content.get('tags') if isinstance(content, dict) else None
    if isinstance(tags, list):
        return [str(t)[:60] for t in tags if isinstance(t, (str, int))][:12]
    if isinstance(tags, str) and tags.strip():
        text = tags.strip()
        if text.startswith('['):
            parsed = _loads(text.replace("'", '"'), None)
            if isinstance(parsed, list):
                return [str(t)[:60] for t in parsed][:12]
        return [t.strip()[:60] for t in text.split(',') if t.strip()][:12]
    return []


def _module(name, filename):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def where(project_root):
    """here, not_set_up, copied, other_computer or moved_out (from small files, never the store);
    unreadable when those files can't be read at all."""
    memory = os.path.join(os.fspath(project_root), 'project_memory')
    if not os.path.isfile(os.path.join(memory, 'memory.sqlite')):
        return 'not_set_up', None
    try:
        state, note = _module('pm700_panel_location', 'memory_v67_location.py').file_location(memory)
    except Exception:  # noqa: BLE001 - one project's odd files never stop the panel
        return 'unreadable', None
    return state or 'here', note


def installed_version(project_root):
    """The engine version installed in the project (x.y.z), or None. Never raises: these are files
    in the project folder, and anything odd in them only means the version is unknown."""
    import re
    memory = Path(os.fspath(project_root)) / 'project_memory'
    try:
        scope = _loads((memory / 'RELEASE-SCOPE.json').read_text(encoding='utf-8')) if (memory / 'RELEASE-SCOPE.json').is_file() else None
    except (OSError, UnicodeError, ValueError):
        scope = None
    value = scope.get('release_version') if isinstance(scope, dict) else None
    if isinstance(value, str) and re.fullmatch(r'\d{1,4}\.\d{1,4}\.\d{1,4}', value):
        return value
    try:
        found = re.search(r"^VERSION\s*=\s*['\"](\d{1,4}\.\d{1,4}\.\d{1,4})['\"]",
                          (memory / 'scripts' / 'memory_v62.py').read_text(encoding='utf-8', errors='replace'), re.M)
        return found.group(1) if found else None
    except (OSError, ValueError):
        return None


def _opened(V, L, project_root, clock, out):
    """A Reader, or None with the project marked unreadable (a file in it the engine can't read):
    one project's files never stop the panel showing the others."""
    try:
        return Reader(V, L, project_root, clock)
    except Exception as error:  # noqa: BLE001 - reported, never raised
        out['state'] = 'unreadable'
        out['problems'] = [{'part': 'open', 'code': getattr(error, 'code', type(error).__name__), 'message': str(error)[:200]}]
        return None


class Reader:
    """One project's stores, read with the engine's own read connections."""

    def __init__(self, V, L, project_root, clock=None):
        self.V, self.L = V, L
        self.root = Path(os.fspath(project_root))
        self.memory = self.root / 'project_memory'
        review = _module('pm700_panel_review', 'memory_v70_person_review.py')
        self.core = review.prepare_core(V, L, self.memory / 'memory.sqlite', seconds=30.0, clock=clock)
        self.problems = []
        self.left_out = []       # 8.0.2: the records the load limit left out of records(), still counted (counts)

    def part(self, name, fn, default):
        try:
            return fn()
        except Exception as error:  # noqa: BLE001 - one part's failure never hides the rest
            self.problems.append({'part': name, 'code': getattr(error, 'code', type(error).__name__),
                                  'message': str(error)[:200]})
            return default

    def durable(self):
        return self.core.connection(maintenance=True)

    def continuity(self):
        return self.core.connection(maintenance=True, plane='continuity')

    # ------------------------------------------------------------ store identity
    def meta(self):
        with self.durable() as conn:
            meta = self.V.metadata(conn)
        return {k: meta.get(k) for k in ('pm_project_id', 'pm_store_epoch', 'schema_version', 'pm_storage_profile')}

    # ------------------------------------------------------------ memories
    def records(self):
        out, versions = [], {}
        with self.durable() as conn:
            heads = [dict(r) for r in conn.execute(
                "SELECT * FROM pm_records WHERE kind IN ('decision','constraint') OR kind IN ('step','task','artifact') "
                "ORDER BY updated_at_ms DESC")]
            notes = [h for h in heads if h['kind'] in ('step', 'task', 'artifact')]
            keep = {(h['kind'], h['record_id']) for h in heads if h['kind'] in ('decision', 'constraint')}
            requests = [h for h in notes if h['kind'] == 'task' and h['authority'] == 'user_intent']
            ordinary = [h for h in notes if not (h['kind'] == 'task' and h['authority'] == 'user_intent')]
            keep |= {(h['kind'], h['record_id']) for h in ordinary[:MAX_NOTES]}
            keep |= {(h['kind'], h['record_id']) for h in requests[:MAX_REQUESTS]}
            self.left_out = [{'kind': h['kind'], 'status': h['status'], 'updated_ms': h['updated_at_ms']}
                             for h in ordinary[MAX_NOTES:]]
            for row in conn.execute('SELECT kind,record_id,version,payload_json,author_json,created_at_ms,operation_id '
                                    'FROM pm_versions ORDER BY kind,record_id,version'):
                key = (row['kind'], row['record_id'])
                if key in keep:
                    versions.setdefault(key, []).append(dict(row))
        for head in heads:
            key = (head['kind'], head['record_id'])
            if key not in keep or key not in versions:
                continue
            out.append(self._record(head, versions[key]))
        return out

    def counts(self, records):
        """8.0.2: how many memories the store holds, however many of them are loaded. records() sends every decision
        and rule and the newest MAX_NOTES other records; the ones it leaves out are counted here by kind and status,
        so a number the control panel shows is never cut short by the load limit. They are the least recently changed
        ones: none of them changed after `omitted_before_ms`, so their status holds for any moment from then on.
        A request (what the person asked for) is not a memory and is not counted, as on the pages."""
        groups = {}
        for head in self.left_out:
            key = (str(head['kind']), str(head['status']))
            groups[key] = groups.get(key, 0) + 1
        loaded = sum(1 for r in records if not r['request'])
        return {'records': loaded + len(self.left_out), 'loaded': loaded,
                'omitted': [{'kind': kind, 'status': status, 'n': n} for (kind, status), n in sorted(groups.items())],
                'omitted_before_ms': max((h['updated_ms'] or 0 for h in self.left_out), default=None)}

    def _record(self, head, versions):
        first, last = versions[0], versions[-1]
        payload = _loads(last['payload_json'], {}) or {}
        content = payload.get('content') or {}
        scope = payload.get('scope') or {}
        author = _loads(first['author_json'], {}) or {}
        accepted_ms = ended_ms = None
        history = []
        for v in versions:
            p = _loads(v['payload_json'], {}) or {}
            who = _loads(v['author_json'], {}) or {}
            status = p.get('status')
            history.append({'version': v['version'], 'status': status, 'at_ms': v['created_at_ms'],
                            'app': app_of(who.get('host_session_key')),
                            'chat': short(who.get('host_session_key')) if who.get('host_session_key') else None,
                            'method': ((p.get('provenance') or {}).get('approval_attestation') or {}).get('method')})
            if status == 'accepted' and accepted_ms is None:
                accepted_ms = v['created_at_ms']
            if status in ('deleted', 'superseded', 'rejected', 'retired') and ended_ms is None:
                ended_ms = v['created_at_ms']
        provenance = payload.get('provenance') or {}
        summary = content.get('summary') or content.get('title') or content.get('description') or content.get('path') or ''
        body = content.get('body') or content.get('details') or ''
        if head['kind'] == 'artifact':
            body = content.get('description') or ''
        if head['kind'] == 'task' and head['authority'] == 'user_intent':
            body = ''
        item = {'kind': head['kind'], 'id': head['record_id'], 'version': head['current_version'],
                'status': head['status'], 'authority': head['authority'], 'required': bool(head['required_candidate']),
                'payload_sha256': head['payload_sha256'], 'summary': str(summary)[:600], 'body': str(body)[:20000],
                'rationale': str(content.get('rationale') or '')[:4000], 'type': content.get('type'),
                'path': content.get('path') if head['kind'] == 'artifact' else None,
                'tags': _tags(content), 'topic_keys': list(scope.get('topic_keys') or [])[:12],
                'scope_level': scope.get('level'), 'task_id': scope.get('task_id'),
                'created_ms': first['created_at_ms'], 'updated_ms': head['updated_at_ms'],
                'accepted_ms': accepted_ms, 'ended_ms': ended_ms, 'deleted_ms': head['deleted_at_ms'],
                'app': app_of(author.get('host_session_key')), 'chat': short(author.get('host_session_key')) if author.get('host_session_key') else None,
                'task_run': short(author.get('task_run_id')) if author.get('task_run_id') else None,
                'supersedes': [{'kind': s.get('kind'), 'id': s.get('id')} for s in (payload.get('supersedes') or []) if isinstance(s, dict)][:20],
                'superseded_by': provenance.get('superseded_by'), 'reason': payload.get('reason'),
                'related': [{'kind': r.get('kind'), 'id': r.get('id')} for r in (content.get('related_refs') or []) if isinstance(r, dict)][:20],
                'approved_by': (provenance.get('approval_attestation') or {}).get('method'),
                'request': head['kind'] == 'task' and head['authority'] == 'user_intent',
                'deleted_by': (provenance.get('review') or {}).get('action') if head['status'] == 'deleted' else None,     # 8.1
                'erased': bool((provenance.get('review') or {}).get('erased')),
                'bytes': len(last['payload_json'].encode('utf-8')), 'history': history[-30:]}
        if item['request']:
            item.update(_request_trail(content, provenance))
        return item

    def handed(self):
        """Which chats each record was given: from the contexts the engine still keeps (each one names the
        records it handed over and the task run, so the chat). Newest first, MAX_HANDED per record."""
        out, since = {}, None
        with self.durable() as conn:
            if not (self.V.table_exists(conn, 'pm_contexts') and self.V.table_exists(conn, 'pm_task_runs')):
                return {'since_ms': None, 'contexts': 0, 'complete': True, 'items': {}}
            chats = {r['task_run_id']: r['host_session_key'] for r in conn.execute('SELECT task_run_id,host_session_key FROM pm_task_runs')}
            rows = conn.execute('SELECT task_run_id,created_at_ms,required_manifest_json,dependency_manifest_json FROM pm_contexts '
                                'ORDER BY created_at_ms DESC LIMIT ?', (MAX_CONTEXTS,)).fetchall()
        for row in rows:
            key = chats.get(row['task_run_id'])
            if not key:
                continue
            since = row['created_at_ms'] if since is None else min(since, row['created_at_ms'])
            chat = short(key)
            for column, how in (('required_manifest_json', 'always'), ('dependency_manifest_json', 'relied')):
                for ref in _loads(row[column], []) or []:
                    if not isinstance(ref, dict) or not isinstance(ref.get('id'), str):
                        continue
                    entry = out.setdefault(str(ref.get('kind')) + ':' + ref['id'], {'chats': [], 'seen': set(), 'total': 0})
                    if chat in entry['seen']:
                        continue
                    entry['seen'].add(chat)
                    entry['total'] += 1
                    if len(entry['chats']) < MAX_HANDED:
                        entry['chats'].append({'chat': chat, 'app': app_of(key), 'at_ms': row['created_at_ms'], 'how': how})
        return {'since_ms': since, 'contexts': len(rows), 'complete': len(rows) < MAX_CONTEXTS,
                'items': {k: {'chats': v['chats'], 'total': v['total']} for k, v in out.items()}}

    def always(self):
        """The always-applies set (every accepted decision and rule that can apply), with sizes."""
        with self.durable() as conn:
            meta = self.V.metadata(conn)
            _, items, required_hash = self.core._required(conn, {'project_id': meta.get('pm_project_id'), 'level': 'project'})
        out = []
        for item in items:
            size = len(self.V.canonical(item).encode('utf-8'))
            out.append({'kind': item.get('kind'), 'id': item.get('id'), 'bytes': size})
        return {'items': out, 'total_bytes': sum(x['bytes'] for x in out), 'required_set_hash': required_hash,
                'search_max_bytes': 65536}

    # ------------------------------------------------------------ checkpoints, chats
    def checkpoints(self):
        out = []
        with self.continuity() as conn:
            rows = conn.execute('SELECT c.checkpoint_id,c.host_session_key,c.agent_id,c.parent_checkpoint_id,c.generation,c.trigger,'
                                'c.status,c.payload_json,c.created_ts,m.task_run_id FROM checkpoints c LEFT JOIN pm_checkpoint_meta m '
                                'ON m.checkpoint_id=c.checkpoint_id ORDER BY c.created_ts DESC LIMIT ?', (MAX_CHECKPOINTS,)).fetchall()
            for row in rows:
                payload = _loads(row['payload_json'], {}) or {}
                out.append({'id': row['checkpoint_id'], 'app': app_of(row['host_session_key']), 'chat': short(row['host_session_key']),
                            'task_run': short(row['task_run_id']) if row['task_run_id'] else None,
                            'parent': row['parent_checkpoint_id'], 'generation': row['generation'], 'trigger': row['trigger'],
                            'status': row['status'], 'created_ms': _ts_ms(row['created_ts']),
                            'title': str(payload.get('last_completed') or payload.get('current_subtask') or payload.get('objective') or '')[:300],
                            'next': str(payload.get('exact_next_action') or '')[:300],
                            'objective': str(payload.get('objective') or '')[:300],
                            'notes': [str(x)[:200] for x in (payload.get('user_constraints') or [])[:5]] if isinstance(payload.get('user_constraints'), list) else [],
                            'bytes': len((row['payload_json'] or '').encode('utf-8'))})
            total = conn.execute('SELECT COUNT(*) FROM checkpoints').fetchone()[0]
        return {'items': out, 'total': total}

    def tidy_up(self, now_ms):
        """8.0.1: what tidy-up passes did lately and how many earlier notes wait (numbers and dates only)."""
        tidy = _module('pm801_panel_tidy_up', 'memory_v801_tidy_up.py')
        catch = _module('pm801_panel_catch_up', 'memory_v801_catch_up.py')
        with self.durable() as durable, self.continuity() as continuity:
            out = tidy.activity(durable, continuity, now_ms)
            out['proposals_waiting'] = tidy.proposals_waiting(durable)
        out['proposals_max'] = tidy.PROPOSALS_MAX[0]
        try:
            raw = self.core.L.read_config_block(str(self.core.directory), 'continuity').get('review_proposals_max')
            if type(raw) is int and tidy.PROPOSALS_MAX[1] <= raw <= tidy.PROPOSALS_MAX[2]:
                out['proposals_max'] = raw
        except Exception:  # noqa: BLE001 - the default stands
            pass
        out['waiting'] = catch.numbers(str(self.core.directory), self.core)
        out['nothing_learned'] = tidy.nothing_learned(out)
        return out

    def checkpoint_search(self):
        """7.2: how far back checkpoint search reaches and the size of its index (counts,
        dates and sizes only; the index is read, never written)."""
        index = _module('pm720_panel_checkpoint_index', 'memory_v72_checkpoint_index.py')
        settings = _module('pm720_panel_config', 'memory_v65_config.py')
        values, _ = settings.parse(self.L.read_config_block(str(self.memory), 'continuity'), keys=('checkpoint_search_enabled',))
        with self.continuity() as conn:
            total = conn.execute('SELECT COUNT(*) FROM checkpoints').fetchone()[0]
            meta = self.V.metadata(conn, 'continuity')
        if not values['checkpoint_search_enabled']:
            return {'state': 'off', 'checkpoints': total}
        identity = self.core._provider_identity() if (self.core.embedding_config or {}).get('mode') != 'off' else None
        found = index.status(self.memory, identity, meta.get('pm_project_id'), meta.get('pm_store_epoch'))
        if not total:
            return {'state': 'empty', 'checkpoints': 0, 'bytes': found.get('bytes') if found else None}
        # 7.2 review (finding 1): when the background chores cannot prepare it, the page says why.
        reason = index.blocked(self.memory, getattr(self.V, 'read_interface', None)) if not (found or {}).get('complete') else None
        if found is None:
            return {'state': 'blocked', 'reason': reason, 'checkpoints': total} if reason else {'state': 'not_ready', 'checkpoints': total}
        if found.get('state') == 'unreadable':
            return {'state': 'unreadable', 'checkpoints': total, 'bytes': found.get('bytes')}
        indexed = found['checkpoints_indexed'] + found['checkpoints_unverified'] + found['checkpoints_other_project']
        state = 'ready' if found['complete'] and indexed >= total else 'building'
        out = {'state': state, 'checkpoints': total,
               'checkpoints_indexed': found['checkpoints_indexed'], 'from': found['from'], 'texts': found['texts'],
               'texts_with_meaning': found.get('texts_with_meaning'), 'meaning': identity is not None,
               'bytes': found['bytes']}
        if state == 'building' and reason:
            out['reason'] = reason
        return out

    def watches(self):
        out = []
        with self.continuity() as conn:
            if not self.V.table_exists(conn, 'pm65_watch'):
                return out
            rows = conn.execute('SELECT * FROM pm65_watch ORDER BY updated_ms DESC LIMIT ?', (MAX_WATCHES,)).fetchall()
            for row in rows:
                state = _loads(row['state_json'], {}) or {}
                sample = state.get('last_sample') or {}
                requests = [dict(r) for r in conn.execute(
                    'SELECT request_id,state,context_generation,created_ms,updated_ms,checkpoint_id FROM pm65_checkpoint_requests '
                    'WHERE watch_key=? ORDER BY created_ms', (row['watch_key'],))]
                episodes = []
                if self.V.table_exists(conn, 'pm65_compaction_episodes'):
                    episodes = [{'state': r['state'], 'created_ms': r['created_ms'], 'updated_ms': r['updated_ms']}
                                for r in conn.execute('SELECT state,created_ms,updated_ms FROM pm65_compaction_episodes WHERE watch_key=? '
                                                      'ORDER BY seq', (row['watch_key'],))]
                verified = state.get('last_verified') or {}
                app = app_of(row['host_session_key'])
                window, known, basis = chat_window(app, state, sample)
                out.append({'watch': short(row['watch_key']), 'app': app, 'chat': short(row['host_session_key']),
                            'task_run': short(row['task_run_id']), 'updated_ms': row['updated_ms'],
                            'used_tokens': sample.get('used_tokens'), 'window_tokens': window,
                            'window_known': known, 'window_basis': basis,
                            'sample_ms': sample.get('timestamp_ms'), 'model': sample.get('model'),
                            'capacity_tokens': state.get('context_capacity_tokens') or state.get('effective_capacity_tokens'),
                            'interval_tokens': state.get('interval_tokens'), 'baseline_tokens': state.get('u_ref'),
                            'meter': {'available': state.get('meter_available'), 'fresh': state.get('meter_fresh'),
                                      'reason': state.get('meter_reason')},
                            'last_hook_ms': state.get('last_hook_ms'), 'last_event': state.get('last_hook_event'),
                            'last_verified_ms': state.get('last_verified_ms') or verified.get('verified_ms'),
                            'last_checkpoint': verified.get('checkpoint_id'),
                            'requests': [{'state': r['state'], 'created_ms': r['created_ms'], 'updated_ms': r['updated_ms'],
                                          'checkpoint': r['checkpoint_id'], 'generation': r['context_generation']} for r in requests][-60:],
                            'compactions': episodes[-20:], 'recovery_due': bool(state.get('recovery_due'))})
        return out

    # ------------------------------------------------------------ history
    def events(self, since_ms):
        out = []
        with self.durable() as conn:
            rows = conn.execute('SELECT ch.change_id,ch.action,ch.kind,ch.record_id,ch.record_version,ch.required_impact,ch.event_json,'
                                'ch.created_at_ms,c.operation_type,c.task_run_id FROM pm_changes ch JOIN pm_commits c ON c.receipt_id=ch.receipt_id '
                                'WHERE ch.created_at_ms>=? ORDER BY ch.change_id DESC LIMIT ?', (since_ms, MAX_EVENTS)).fetchall()
            for row in rows:
                event = _loads(row['event_json'], {}) or {}
                out.append({'at_ms': row['created_at_ms'], 'action': row['action'], 'kind': row['kind'], 'id': row['record_id'],
                            'version': row['record_version'], 'operation': row['operation_type'], 'required': bool(row['required_impact']),
                            'review': event.get('review'), 'click': event.get('click') if isinstance(event.get('click'), str) else None,   # 8.1
                            'reason': event.get('reason') if isinstance(event.get('reason'), str) else None})
            jobs = {r[0]: r[1] for r in conn.execute("SELECT state,COUNT(*) FROM pm_jobs WHERE state IN ('failed','blocked','retry_wait') GROUP BY state")}
            moves = _loads(self.V.metadata(conn).get('pm_move_history'), []) or []
        return {'items': out, 'jobs': jobs, 'moves': moves if isinstance(moves, list) else []}


# ---------------------------------------------------------------- 7.6.0: look-alikes and possible clashes
DUPLICATE_AT = 0.92          # meaning fingerprints this close: very likely the same thing said twice
CLASH_AT = 0.80              # close in meaning, and one side says "not" or another number: worth a look
MAX_PAIRS = 24
MAX_COMPARED = 400
NEGATIONS = ('not', 'never', 'no', "don't", 'dont', "doesn't", "won't", 'cannot', "can't", 'without', 'avoid', 'stop',
             'forbid', 'forbidden', 'disable', 'disabled', 'off')


def _words(text):
    import re
    return re.findall(r"[a-z0-9']+", str(text or '').lower())


def _numbers(text):
    import re
    return set(re.findall(r'\b\d+(?:[.,]\d+)?\b', str(text or '')))


def _clash_reasons(a, b):
    why = []
    na = any(w in NEGATIONS for w in _words(a['summary'] + ' ' + a['body']))
    nb = any(w in NEGATIONS for w in _words(b['summary'] + ' ' + b['body']))
    if na != nb:
        why.append('one_says_not')
    xa, xb = _numbers(a['summary'] + ' ' + a['body']), _numbers(b['summary'] + ' ' + b['body'])
    if xa and xb and xa != xb:
        why.append('different_numbers')
    return why


def alike_limits(L, model):
    """8.3.0: (possible clash, very likely the same) for fingerprints of this search model."""
    alike = getattr(L, 'alike', None)
    return (alike(model, 'clash'), alike(model, 'duplicate')) if alike else (CLASH_AT, DUPLICATE_AT)


def similar(V, L, project_root, *, clock=None):
    """Decisions and rules whose meaning fingerprints are very close (likely duplicates), or close with "not" or another
    number on one side (possible clashes). Candidates only, never verdicts; nothing is changed. No language model:
    the fingerprints the project's search already keeps, compared here. Records without a fingerprint are counted."""
    import math
    import struct
    reader = Reader(V, L, project_root, clock=clock)
    with reader.durable() as conn:
        heads = [dict(r) for r in conn.execute(
            "SELECT kind,record_id,current_version,status FROM pm_records WHERE kind IN ('decision','constraint') "
            "AND deleted_at_ms IS NULL AND status IN ('accepted','proposed') ORDER BY updated_at_ms DESC LIMIT ?",
            (MAX_COMPARED,))]
        texts, vectors = {}, {}
        for head in heads:
            key = (head['kind'], head['record_id'])
            row = conn.execute('SELECT payload_json FROM pm_versions WHERE kind=? AND record_id=? AND version=?',
                               (head['kind'], head['record_id'], head['current_version'])).fetchone()
            content = ((_loads(row['payload_json'], {}) or {}).get('content') or {}) if row else {}
            texts[key] = {'kind': head['kind'], 'id': head['record_id'], 'version': head['current_version'],
                          'status': head['status'], 'summary': str(content.get('summary') or content.get('title') or '')[:600],
                          'body': str(content.get('body') or '')[:4000]}
        rows = conn.execute('SELECT kind,record_id,record_version,provider_fingerprint,model_id,dimension,vector FROM pm_vectors '
                            "WHERE kind IN ('decision','constraint')").fetchall()
    by_provider = {}
    for row in rows:
        key = (row['kind'], row['record_id'])
        if key in texts and texts[key]['version'] == row['record_version']:
            by_provider.setdefault(row['provider_fingerprint'], {})[key] = row
    provider = max(by_provider, key=lambda k: len(by_provider[k])) if by_provider else None
    clash_at, duplicate_at = alike_limits(L, next(iter(by_provider[provider].values()))['model_id'] if provider else None)
    for key, row in (by_provider.get(provider) or {}).items():
        try:
            values = struct.unpack('<%df' % row['dimension'], row['vector'])
        except struct.error:
            continue
        norm = math.sqrt(sum(v * v for v in values)) or 1.0
        vectors[key] = [v / norm for v in values]
    keys = list(vectors)
    pairs = []
    for i in range(len(keys)):
        a = vectors[keys[i]]
        for j in range(i + 1, len(keys)):
            score = sum(x * y for x, y in zip(a, vectors[keys[j]]))
            if score < clash_at:
                continue
            ra, rb = texts[keys[i]], texts[keys[j]]
            why = _clash_reasons(ra, rb)
            kind = 'duplicate' if score >= duplicate_at and not why else 'clash' if why else None
            if kind:
                pairs.append({'kind': kind, 'score': round(score, 3), 'why': why,
                              'a': {k: ra[k] for k in ('kind', 'id', 'version', 'status', 'summary')},
                              'b': {k: rb[k] for k in ('kind', 'id', 'version', 'status', 'summary')}})
    pairs.sort(key=lambda p: (p['kind'] != 'clash', -p['score']))
    return {'pairs': pairs[:MAX_PAIRS], 'more': max(0, len(pairs) - MAX_PAIRS), 'checked': len(keys),
            'missing': len(texts) - len(keys), 'records': len(texts)}


def summary(V, L, project_root, *, now_ms=None, clock=None):
    """The Home card: state, counts, waiting, always-applies size, last checkpoint, chats now."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    state, note = where(project_root)
    out = {'state': state, 'version': installed_version(project_root), 'moved_out': note if state == 'moved_out' else None}
    if state not in ('here', 'moved_out'):
        return out
    reader = _opened(V, L, project_root, clock, out)
    if reader is None:
        return out
    out['store'] = reader.part('meta', reader.meta, {})
    records = reader.part('records', reader.records, [])
    counts = reader.part('counts', lambda: reader.counts(records), None)
    knowledge = [r for r in records if r['kind'] in ('decision', 'constraint')]
    memories = [r for r in records if not r['request'] and r['status'] not in ('deleted',)]
    # 8.0.2: the memories the load limit left out are counted too
    more = sum(g['n'] for g in (counts or {}).get('omitted', []) if g['status'] not in ('deleted',))
    always = reader.part('always', reader.always, {'items': [], 'total_bytes': 0})
    cps = reader.part('checkpoints', reader.checkpoints, {'items': [], 'total': 0})
    watches = reader.part('watches', reader.watches, [])
    out['checkpoint_search'] = reader.part('checkpoint_search', reader.checkpoint_search, None)
    out['tidy_up'] = reader.part('tidy_up', lambda: reader.tidy_up(now_ms), None)
    out.update(
        memories=len(memories) + more, counts=counts, permanent=len([r for r in knowledge if r['status'] == 'accepted']),
        waiting=[{'kind': r['kind'], 'id': r['id'], 'summary': r['summary'], 'app': r['app'], 'created_ms': r['created_ms']}
                 for r in knowledge if r['status'] == 'proposed'],
        always_count=len(always['items']), always_bytes=always['total_bytes'],
        checkpoints=cps['total'], last_checkpoint_ms=cps['items'][0]['created_ms'] if cps['items'] else None,
        created_recent=[r['created_ms'] for r in memories if r['created_ms'] and r['created_ms'] >= now_ms - RECENT_DAYS * DAY_MS],
        apps=sorted({r['app'] for r in records} | {c['app'] for c in cps['items']} - {'other', 'panel', 'cli'}),
        chats_now=[{'app': w['app'], 'used_tokens': w['used_tokens'], 'window_tokens': w['window_tokens'],
                    'window_known': w['window_known'], 'window_basis': w['window_basis'],
                    'capacity_tokens': w['capacity_tokens'], 'updated_ms': w['updated_ms']}
                   for w in watches if w['updated_ms'] and now_ms - w['updated_ms'] <= 15 * 60000],
        overdue=sum(1 for w in watches for r in w['requests'] if r['state'] == 'overdue' and now_ms - r['updated_ms'] <= DAY_MS),
        last_activity_ms=max([r['updated_ms'] for r in records if r['updated_ms']] + [c['created_ms'] or 0 for c in cps['items'][:1]] + [0]) or None,
        problems=reader.problems)
    return out


def tidy_up(V, L, project_root, *, now_ms=None, clock=None):
    """8.0.1: the tidy-up numbers alone (what summary() and detail() carry as "tidy_up"), for a caller that follows
    them while a catch-up runs. None when the memory is not here or cannot be read."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    state, _ = where(project_root)
    if state not in ('here', 'moved_out'):
        return None
    out = {}
    reader = _opened(V, L, project_root, clock, out)
    if reader is None:
        return None
    return reader.part('tidy_up', lambda: reader.tidy_up(now_ms), None)


def sorted_between(V, L, project_root, start_ms, end_ms, *, clock=None):
    """8.3.0: what became of this project's notes between two moments (evening sorting's line): {'sorted', 'saved',
    'proposed'}, or None when the memory is not here or cannot be read."""
    if where(project_root)[0] not in ('here', 'moved_out'):
        return None
    reader = _opened(V, L, project_root, clock, {})
    if reader is None:
        return None

    def count():
        with reader.durable() as durable, reader.continuity() as continuity:
            return _module('pm801_panel_tidy_up', 'memory_v801_tidy_up.py').done_between(durable, continuity, int(start_ms), int(end_ms))
    return reader.part('sorted_between', count, None)


LONGER = {'decision': 'body', 'constraint': 'body', 'step': 'details', 'task': 'next_action', 'artifact': None}


def _words_of(kind, row):
    """One version of a memory as the page shows it: the short line, the longer text under it, when and by whom."""
    payload, author = _loads(row['payload_json'], {}) or {}, _loads(row['author_json'], {}) or {}
    content, review = payload.get('content') or {}, (payload.get('provenance') or {}).get('review') or {}
    short_line = (content.get('description') or content.get('path')) if kind == 'artifact' else content.get('summary')
    text = str(content.get(LONGER[kind]) or '') if LONGER[kind] else ''
    return {'version': row['version'], 'at_ms': row['created_at_ms'], 'status': payload.get('status'), 'app': app_of(author.get('host_session_key')),
            'click': review.get('action'), 'summary': str(short_line or '')[:20000], 'text': '' if text.strip() == str(short_line or '').strip() else text[:60000],
            'why': str(content.get('rationale') or '')[:20000], 'erased': bool(review.get('erased'))}


def record(V, L, project_root, kind, record_id, *, clock=None):
    """One decision or rule in full: exactly the item chats are given while it applies (the engine's
    own always-applies item, complete: every content field, where it came from, its evidence and
    scope), with the version and content hash it has now and the store it is in. The control panel
    shows all of it before the person can accept it, and accepts only that version."""
    if kind not in ('decision', 'constraint', 'step', 'task', 'artifact') or not isinstance(record_id, str) or not 0 < len(record_id) <= 128:
        raise ValueError('That kind of memory can’t be shown in full.')
    state, _ = where(project_root)
    if state not in ('here', 'moved_out'):
        return {'state': state, 'found': False}
    reader = Reader(V, L, project_root, clock)
    with reader.durable() as conn:
        meta = V.metadata(conn)
        head, payload = reader.core._head(conn, kind, record_id)
        if head is None or payload is None:
            return {'state': state, 'found': False}
        item = reader.core._item(payload, complete=True, head=head) if kind in ('decision', 'constraint') else {
            'kind': kind, 'id': record_id, 'version': head['current_version'], 'status': head['status'], 'content': payload.get('content') or {}}
        # 8.1: its words, and the words of every version before it, for the page (the person can read and edit them)
        words = [dict(r) for r in conn.execute('SELECT version,payload_json,author_json,created_at_ms FROM pm_versions WHERE kind=? AND '
                                               'record_id=? ORDER BY version DESC LIMIT 40', (kind, record_id))]
    return {'state': state, 'found': True, 'kind': kind, 'id': record_id, 'version': head['current_version'],
            'payload_sha256': head['payload_sha256'], 'status': head['status'], 'authority': head['authority'],
            'item': item, 'bytes': len(V.canonical(item).encode('utf-8')), 'versions': [_words_of(kind, row) for row in words],
            'store': {'pm_project_id': meta.get('pm_project_id'), 'pm_store_epoch': meta.get('pm_store_epoch')}}


def detail(V, L, project_root, *, now_ms=None, clock=None, history_days=30):
    """Everything the project pages draw: records with their history, the always-applies set,
    checkpoints, the context watch per chat, recent events."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    state, note = where(project_root)
    out = {'state': state, 'version': installed_version(project_root), 'moved_out': note if state == 'moved_out' else None}
    if state not in ('here', 'moved_out'):
        return out
    reader = _opened(V, L, project_root, clock, out)
    if reader is None:
        return out
    out['store'] = reader.part('meta', reader.meta, {})
    out['records'] = reader.part('records', reader.records, [])
    out['counts'] = reader.part('counts', lambda: reader.counts(out['records']), None)
    out['always'] = reader.part('always', reader.always, {'items': [], 'total_bytes': 0, 'search_max_bytes': 65536})
    out['checkpoints'] = reader.part('checkpoints', reader.checkpoints, {'items': [], 'total': 0})
    out['checkpoint_search'] = reader.part('checkpoint_search', reader.checkpoint_search, None)
    out['tidy_up'] = reader.part('tidy_up', lambda: reader.tidy_up(now_ms), None)
    out['watches'] = reader.part('watches', reader.watches, [])
    out['events'] = reader.part('events', lambda: reader.events(now_ms - history_days * DAY_MS), {'items': [], 'jobs': {}, 'moves': []})
    out['handed'] = reader.part('handed', reader.handed, {'since_ms': None, 'contexts': 0, 'complete': True, 'items': {}})
    out['problems'] = reader.problems
    return out
