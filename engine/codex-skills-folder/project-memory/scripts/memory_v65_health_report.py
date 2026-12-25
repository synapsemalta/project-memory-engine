# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.7 (F21): a plain health report on top of health_status. Read only.

People read the health answer before an AI does, and the detailed fields contradicted
each other in plain sight ("unknown" next to "verified in use"; "759 waiting" with no word
on whether that matters). This module adds `report`: a few short lines plus the same facts
as fields. Counts, states and times only: nothing from any chat, file or record is read.
"""
from __future__ import annotations

import json
import os

PRIVACY = 'Counts, states and times only: nothing from your chats or files is read or shown.'
COWORK_NO_HOOKS = ('Cowork has no hooks: that is normal there. The AI saves checkpoints at milestones itself; '
                   'recall works as usual.')
MAX_JOB_ROWS = 5000


def _minutes(now_ms, then_ms):
    if type(then_ms) is not int or type(now_ms) is not int:
        return None
    return max(0, (now_ms - then_ms) // 60000)


def _ago(minutes):
    if minutes is None:
        return 'at an unknown time'
    if minutes < 1:
        return 'just now'
    if minutes < 120:
        return f'{minutes} minute{"s" if minutes != 1 else ""} ago'
    hours = minutes // 60
    if hours < 48:
        return f'{hours} hours ago'
    return f'{hours // 24} days ago'


def hooks_part(output, now_ms):
    """Working (last seen), not running here (reason and fix), not seen yet, or none expected."""
    host = output.get('observed_host')
    if host == 'cowork':
        return {'state': 'none_expected', 'line': COWORK_NO_HOOKS}
    note = output.get('hook_dispatcher') if isinstance(output.get('hook_dispatcher'), dict) else None
    seen = [h.get('observed_ms') for h in output.get('last_hooks') or [] if type(h.get('observed_ms')) is int]
    last = max(seen) if seen else None
    integration = output.get('integration') if isinstance(output.get('integration'), dict) else {}
    if note and (last is None or note.get('observed_ms', 0) >= last):
        return {'state': 'not_running', 'reason': note.get('reason'), 'fix': note.get('remedy'),
                'last_seen_minutes': _minutes(now_ms, last),
                'line': 'Hooks: not running in this project. ' + (note.get('remedy') or '')}
    if integration.get('hook_entries_present') is False:
        return {'state': 'not_installed', 'reason': 'hook_entries_missing',
                'fix': 'Open Project Memory Setup and choose Install / update for this app.',
                'line': 'Hooks: not installed for this app. Open Project Memory Setup and choose Install / update.'}
    if last is None:
        return {'state': 'not_seen_yet', 'last_seen_minutes': None,
                'line': 'Hooks: none seen for this chat yet. They run when a message is sent; '
                        'until then the AI saves checkpoints itself.'}
    minutes = _minutes(now_ms, last)
    return {'state': 'working', 'last_seen_minutes': minutes, 'line': 'Hooks: working (last seen ' + _ago(minutes) + ').'}


def _setup_projects():
    """Setup's project list (its private state file), or None. Fail closed; never content."""
    try:
        from memory_v651_standing_grant import setup_state_file, _read_private, _strict_json
        path = setup_state_file()
        if path is None:
            return None
        state = _strict_json(_read_private(path))
        projects = state.get('projects') if isinstance(state, dict) else None
        return projects if isinstance(projects, dict) else None
    except Exception:  # noqa: BLE001 - an observation only
        return None


def saving_part(project_root, projects=None):
    """Saving per app: Codex saves through its hooks; Claude Code and Cowork need their Setup switch."""
    projects = _setup_projects() if projects is None else projects
    entry = None
    if isinstance(projects, dict):
        # 6.6.7: both sides the same way, so one folder written two ways (a short or linked name,
        # another drive spelling on Windows) is still the same project.
        def same(path):
            return os.path.normcase(os.path.realpath(os.fspath(path)))
        named = same(project_root)
        found = [value for key, value in projects.items() if isinstance(key, str) and same(key) == named]
        entry = found[0] if len(found) == 1 and isinstance(found[0], dict) else None
    hosts = entry.get('hosts') if entry and isinstance(entry.get('hosts'), list) else []

    def switch(host, field):
        if entry is None:
            return 'unknown'
        if host not in hosts:
            return 'not_set_up'
        value = entry.get(field)
        return 'on' if isinstance(value, dict) and value.get('state') == 'active' else 'off'

    state = {'codex': ('through_hooks' if 'codex' in hosts else 'not_set_up') if entry is not None else 'unknown',
             'claude_code': switch('claude-code', 'claude_code_grant'),
             'cowork': switch('cowork', 'cowork_grant')}
    words = {'through_hooks': 'saves through its hooks', 'on': 'on', 'off': 'off (Setup can turn it on)',
             'not_set_up': 'not set up here', 'unknown': 'unknown'}
    state['line'] = ('Saving: Codex ' + words[state['codex']] + '; Claude Code ' + words[state['claude_code']] +
                     '; Cowork ' + words[state['cowork']] + '.')
    return state


BACKGROUND_STATUS = ('runtime', 'background', 'status.json')
BACKGROUND_SKIPPED = {'switched_off': 'switched off (continuity background_chores_enabled)',
                      'jobs_disabled': 'off while memory_interface jobs are disabled',
                      'offline_copy': 'not used for an offline-copy store',
                      'not_ready': 'not running, the store is not ready for them (a migration or restore, or a copied store)'}


def _count(value):
    return value if type(value) is int and 0 <= value < 10 ** 9 else 0


def background_part(directory, now_ms):
    """6.6.8 (F61): when the background chores last ran and what they did, from their own
    status file (counts, codes and times only). None when they have not run here yet."""
    try:
        path = os.path.join(os.fspath(directory), *BACKGROUND_STATUS)
        if os.path.islink(path) or os.path.getsize(path) > 8192:
            return None
        with open(path, encoding='utf-8') as stream:
            status = json.load(stream)
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(status, dict) or status.get('format') != 1 or type(status.get('finished_at_ms')) is not int:
        return None
    if type(now_ms) is not int:
        import time
        now_ms = int(time.time() * 1000)

    def part(name):
        return status.get(name) if isinstance(status.get(name), dict) else {}
    index, deliveries, embeddings, tidy = part('index'), part('deliveries'), part('embeddings'), part('tidy_up')
    done = {'continuity': _count(deliveries.get('done')), 'index': _count(index.get('done')) + _count(index.get('retired_covered')),
            'vectors': _count(embeddings.get('done')), 'tidied': _count(tidy.get('retired_jobs')) + _count(tidy.get('closed_runs'))}
    waiting = _count(deliveries.get('waiting_for_idle_chat')) + _count(deliveries.get('waiting_for_capture'))
    result = status.get('result') if status.get('result') in ('done', 'busy', 'skipped', 'error') else 'error'
    out = {'last_run_minutes': _minutes(now_ms, status['finished_at_ms']), 'result': result, 'done': done,
           'waiting_for_chats': waiting}
    if result == 'skipped':
        out['line'] = 'Background chores: ' + BACKGROUND_SKIPPED.get(status.get('reason'), 'not running here') + '.'
        return out
    did = []
    for count, one, many in ((done['continuity'], 'continuity update', 'continuity updates'),
                             (done['index'], 'INDEX job', 'INDEX jobs'),
                             (done['vectors'], 'search vector', 'search vectors'),
                             (done['tidied'], 'old job tidied', 'old jobs tidied')):
        if count:
            did.append(f'{count} {one if count == 1 else many}')
    line = 'Background chores: last ran ' + _ago(out['last_run_minutes']) + (' (' + ', '.join(did) + ')' if did else ', nothing was due')
    if result == 'busy':
        line += '; the store was busy, so they try again in a few minutes'
    elif result == 'error':
        line += '; they stopped early and try again later'
    if waiting:
        line += f'; {waiting} {"waits for a chat" if waiting == 1 else "wait for chats"} still in use'
    out['line'] = line + '.'
    return out


def jobs_part(conn, task_run_id, directory=None, now_ms=None):
    """Waiting background jobs by whose they are; none of them blocks saving."""
    try:
        runs = {row[0]: row[1] for row in conn.execute('SELECT task_run_id,status FROM pm_task_runs')}
        rows = conn.execute("""SELECT j.kind,j.state,j.payload_json,c.task_run_id FROM pm_jobs j
            JOIN pm_commits c ON c.receipt_id=j.receipt_id
            WHERE j.state IN ('queued','retry_wait','running','blocked','failed') LIMIT ?""", (MAX_JOB_ROWS + 1,)).fetchall()
    except Exception:  # noqa: BLE001 - an observation only
        return None
    counts = {'this_chat': 0, 'open_chats': 0, 'closed_chats': 0, 'no_chat': 0}
    states = {'waiting': 0, 'running': 0, 'blocked': 0, 'failed': 0}
    for kind, state, payload, run in rows[:MAX_JOB_ROWS]:
        bucket = {'queued': 'waiting', 'retry_wait': 'waiting'}.get(state, state)
        states[bucket] = states.get(bucket, 0) + 1
        if bucket != 'waiting':
            continue
        if run is None and kind == 'continuity_delivery':
            try:
                run = json.loads(payload).get('task_run_id')
            except (TypeError, ValueError, AttributeError):
                run = None
        if run is None:
            counts['no_chat'] += 1
        elif run == task_run_id:
            counts['this_chat'] += 1
        elif runs.get(run) == 'active':
            counts['open_chats'] += 1
        else:
            counts['closed_chats'] += 1
    out = {'waiting': states['waiting'], 'running': states['running'], 'blocked': states['blocked'],
           'failed': states['failed'], 'counts_complete': len(rows) <= MAX_JOB_ROWS, **counts,
           'blocks_saving': False}
    parts = []
    if counts['this_chat']:
        parts.append(f"{counts['this_chat']} for this chat (they run after its next save)")
    if counts['open_chats']:
        parts.append(f"{counts['open_chats']} for other open chats")
    if counts['closed_chats']:
        parts.append(f"{counts['closed_chats']} left by closed chats (they change nothing now)")
    if counts['no_chat']:
        parts.append(f"{counts['no_chat']} for the project itself")
    if not states['waiting']:
        line = 'Background jobs: none waiting.'
    else:
        line = f"Background jobs: {states['waiting']} waiting" + (': ' + '; '.join(parts) if parts else '') + '. None blocks saving.'
    if states['failed']:
        line += f" {states['failed']} failed after their retries: jobs_status lists them."
    if directory is not None:
        # 6.6.8 (F61): and what the background chores did with them, in the same plain line.
        try:
            background = background_part(directory, now_ms)
        except Exception:  # noqa: BLE001 - an observation only
            background = None
        if background:
            out['background'] = {k: v for k, v in background.items() if k != 'line'}
            line += ' ' + background['line']
    out['line'] = line
    return out


def vector_counts(conn, core, digest):
    """6.6.7 (F47): about how many current notes have a search vector from the project's model
    (counted by record, without reading any vector or note). Setup's count is exact."""
    identity = core._provider_identity()
    dimensions = [row[0] for row in conn.execute('SELECT DISTINCT dimension FROM pm_vectors')]
    fingerprints = [digest(dict(identity, dimension=d)) for d in dimensions if type(d) is int]
    total = conn.execute("SELECT COUNT(*) FROM pm_records WHERE deleted_at_ms IS NULL "
                         "AND status NOT IN ('deleted','superseded')").fetchone()[0]
    found = 0
    if fingerprints:
        marks = ','.join('?' for _ in fingerprints)
        found = conn.execute("SELECT COUNT(*) FROM pm_records h WHERE h.deleted_at_ms IS NULL "
                             "AND h.status NOT IN ('deleted','superseded') AND EXISTS (SELECT 1 FROM pm_vectors v "
                             "WHERE v.kind=h.kind AND v.record_id=h.record_id AND v.provider_fingerprint IN (" + marks + "))",
                             fingerprints).fetchone()[0]
    return {'records': total, 'with_vector': found}


def search_part(core, legacy, vectors=None):
    """Which search model this project uses, whether it is loaded now, and how many notes it can find."""
    config = getattr(core, 'embedding_config', None) or {}
    model, mode = config.get('model'), config.get('mode')
    if mode == 'off':
        return {'model': model, 'mode': 'off', 'loaded': None,
                'line': 'Search model: off for this project; search works by keywords.'}
    state = 'unknown'
    try:
        state, _ = legacy.embedding_model_state(config.get('endpoint'), model, timeout=0.3)
    except Exception:  # noqa: BLE001 - an observation only
        state = 'unknown'
    words = {'warm': 'loaded', 'cold': 'asleep (the next search wakes it, a few seconds)',
             'unknown': 'not answering right now (search still works by keywords)'}
    out = {'model': model, 'mode': mode, 'loaded': {'warm': True, 'cold': False}.get(state),
           'line': f'Search model: {model}, {words.get(state, words["unknown"])}.'}
    plan = None
    try:
        # 6.6.8 (F51): a switch or fill Setup handed to the background chores.
        from memory_v65_search_plan import describe as describe_plan
        plan = describe_plan(core.directory)
    except Exception:  # noqa: BLE001 - an observation only
        plan = None
    if vectors and vectors.get('records'):
        out.update(notes=vectors['records'], notes_with_vector=vectors['with_vector'])
        if vectors['with_vector'] >= vectors['records']:
            out['line'] += f' Every saved note ({vectors["records"]:,}) can be found by meaning.'
        elif plan is None:
            out['line'] += (f' About {vectors["with_vector"]:,} of {vectors["records"]:,} saved notes can be found by meaning; '
                            'the rest by keywords until Project Memory Setup prepares them (Install / update).')
        else:
            out['line'] += (f' About {vectors["with_vector"]:,} of {vectors["records"]:,} saved notes can be found by meaning; '
                            'the rest by keywords until they are prepared.')
    if plan is not None:
        out['background_plan'] = True
        out['line'] += ' ' + plan
    return out


def _megabytes(value):
    return f'{value / 1048576:.1f} MB' if value >= 104858 else f'{max(1, round(value / 1024))} KB'


def checkpoint_search_part(core):
    """7.2: how far back checkpoint search reaches, how much of it works by meaning, and the
    size of its index (counts, dates and sizes only)."""
    import sys
    from memory_v65_config import parse
    from memory_v72_checkpoint_index import blocked, status as index_status
    values, _ = parse(core.L.read_config_block(str(core.directory), 'continuity'), keys=('checkpoint_search_enabled',))
    if not values['checkpoint_search_enabled']:
        return {'state': 'off', 'line': 'Checkpoint search: off for this project (continuity checkpoint_search_enabled).'}
    total = project_id = store_epoch = None
    try:
        with core.connection(plane='continuity', maintenance=True) as conn:
            meta = core._assert_continuity(conn)
            project_id, store_epoch = meta.get('pm_project_id'), meta.get('pm_store_epoch')
            total = conn.execute('SELECT COUNT(*) FROM checkpoints').fetchone()[0]
    except Exception:  # noqa: BLE001 - an observation only
        total = None
    identity = None
    if (getattr(core, 'embedding_config', None) or {}).get('mode') != 'off':
        identity = core._provider_identity()
    found = index_status(core.directory, identity, project_id, store_epoch)
    if total == 0:
        return {'state': 'empty', 'checkpoints': 0, 'line': 'Checkpoint search: no checkpoints saved here yet.'}
    reason = None
    if found is None or not found.get('complete'):
        reason = blocked(core.directory, getattr(sys.modules.get(type(core).__module__), 'read_interface', None))
    if found is None:
        if reason:
            return {'state': 'blocked', 'reason': reason, 'checkpoints': total, 'line': 'Checkpoint search: ' + BLOCKED_LINES[reason]}
        return {'state': 'not_ready', 'checkpoints': total,
                'line': 'Checkpoint search: being prepared by the background chores while apps save in this project '
                        '(every checkpoint is read once, newest first).'}
    if found.get('state') == 'unreadable':
        return {'state': 'unreadable', 'line': 'Checkpoint search: its index cannot be read now; the background chores '
                                               'start it again (it is rebuilt from the checkpoints).'}
    indexed = found['checkpoints_indexed'] + found['checkpoints_unverified'] + found['checkpoints_other_project']
    out = {'state': 'ready' if found['complete'] and total is not None and indexed >= total else 'building',
           'checkpoints': total, 'checkpoints_indexed': found['checkpoints_indexed'], 'from': found['from'],
           'texts': found['texts'], 'texts_with_meaning': found.get('texts_with_meaning'), 'bytes': found['bytes']}
    since = f" (from {found['from']})" if found['from'] else ''
    if out['state'] == 'ready':
        line = f"Checkpoint search: all {found['checkpoints_indexed']:,} checkpoints{since}, by words"
    else:
        of = f'{total:,}' if total is not None else 'all'
        line = f"Checkpoint search: {found['checkpoints_indexed']:,} of {of} checkpoints so far{since}, by words"
    meaning = found.get('texts_with_meaning')
    if identity is None:
        line += '; search by meaning is off for this project'
    elif meaning is not None and found['texts']:
        line += (f"; all {found['texts']:,} of their texts by meaning too" if meaning >= found['texts'] else
                 f"; {meaning:,} of their {found['texts']:,} texts by meaning so far (the rest while the search model is loaded)")
    out['line'] = line + f". Its index takes {_megabytes(found['bytes'])}."
    if out['state'] == 'building' and reason:
        out.update(state='blocked', reason=reason)
        out['line'] += ' The rest ' + BLOCKED_LINES[reason]
    return out


# 7.2 review (finding 1): when the background chores cannot prepare it, say so instead of "being prepared".
BLOCKED_LINES = {
    'chores_off': 'cannot be prepared, as the background chores are off for this project (continuity background_chores_enabled).',
    'jobs_off': 'cannot be prepared, as background jobs are off for this project (memory_interface jobs).',
    'offline_copy': 'cannot be prepared here, as this memory is kept as an offline copy.',
}


def tidy_up_part(core, now_ms):
    """8.0.1: what tidy-up passes saved in the last seven days and how many earlier notes wait (numbers only)."""
    import memory_v801_tidy_up as tidy
    import memory_v801_catch_up as catch_up
    with core.connection(maintenance=True) as durable:
        with core.connection(plane='continuity', maintenance=True) as continuity:
            core._assert_continuity(continuity)
            week = tidy.activity(durable, continuity, now_ms, passes=0)
        proposals = tidy.proposals_waiting(durable)
    waiting = catch_up.numbers(str(core.directory), core)
    learned = week['learned']
    out = {'days': week['days'], 'promoted': learned['promoted'], 'proposed': learned['proposed'],
           'passes': week['passes_in_days'], 'notes_decided': week['notes_decided_in_days'],
           'proposals_waiting': proposals, 'notes_waiting': waiting.get('notes_waiting') if waiting.get('ready') else None,
           'nothing_learned': tidy.nothing_learned(week)}
    line = ('Tidy-up, last ' + str(week['days']) + ' days: ' + str(learned['promoted']) + ' saved as lasting memory, ' +
            str(learned['proposed']) + ' proposed; ' + str(proposals) + ' proposal(s) wait for the person.')
    if out['notes_waiting'] is not None:
        line += ' ' + format(out['notes_waiting'], ',') + ' earlier note(s) wait to be sorted.'
    if out['nothing_learned']:
        line += (' Passes sorted ' + str(week['notes_decided_in_days']) + ' notes and saved none: promote what lasts and '
                 'propose what should be a rule in the next pass.')
    out['line'] = line
    return out


def build(core, legacy, output, request, jobs=None, vectors=None):
    """The report for one health answer. Never raises; any part it cannot read is left out.
    `jobs` is jobs_part() read inside the caller's own store connection."""
    now_ms = core.now()
    report = {'format': 1, 'privacy': PRIVACY}
    parts = [('hooks', lambda: hooks_part(output, now_ms)),
             ('saving', lambda: saving_part(core.directory.parent)),
             ('jobs', lambda: jobs),
             ('search', lambda: search_part(core, legacy, vectors)),
             ('checkpoint_search', lambda: checkpoint_search_part(core)),
             ('tidy_up', lambda: tidy_up_part(core, now_ms))]
    lines = []
    for name, make in parts:
        try:
            value = make()
        except Exception:  # noqa: BLE001 - one unreadable part never hides the others
            value = None
        if value:
            report[name] = value
            lines.append(value['line'])
    lines.append(PRIVACY)
    report['lines'] = lines
    return report
