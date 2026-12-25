# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.0.1: the notes that piled up, grouped, so chats can work through them.

A tidy-up pass sorts the notes of its own chat. Notes of chats that ended without saving them stay where they are:
searchable history, never lasting memory. This module keeps a project-wide list of those notes (what the person
said as constraints, evidence, open questions), grouped when they say the same thing, so any chat of the project can
take a few, most-said first, restate them in its own checkpoint and save them through a normal pass. Nothing is
saved from here and nothing is saved without a chat reading it.

Its own file, runtime/catch-up.sqlite, beside the checkpoint index. It is derived: the groups come from the
checkpoint index (each distinct text once, how often and when it was said, its search vector from the project's own
search model), and what is already dealt with comes from the note ledger (a note that became a record, or was
rejected or superseded, in any chat). So it can always be rebuilt; backups, Setup's update copies and Move leave it
out, and a file that is damaged or belongs to another project or store epoch is started again.

Grouping by meaning needs the search vectors the checkpoint index already holds; this module never calls a model.
Without vectors every distinct text is its own group. Filled by the background chores a little at a time, most-said
texts first, so the list is useful long before it is complete.

Everything this module reports about its work is counts, states and dates. Only feed() returns note texts, to a chat
of the same project, as the tidy-up queue does.
"""
from __future__ import annotations

import contextlib
import json
import operator
import os
import sqlite3
import time

FORMAT = 1
NAME = 'catch-up.sqlite'
FIELDS = ('user_constraints', 'evidence', 'open_questions')       # in the order the feed serves them
SAME_MEANING = 0.86          # two texts at least this alike (cosine of their search vectors) say the same thing
STEP_SECONDS = 3.0
LEDGER_BATCH = 2000
TEXT_BATCH = 400
MAX_FEED_CHARS = 2000        # a longer note is not served (it could not be restated word for word in one line)
FINAL = {'promoted': 'saved', 'read_back': 'saved', 'rejected': 'dropped', 'superseded': 'dropped'}
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS handled (
  text_key BLOB PRIMARY KEY,
  outcome TEXT NOT NULL CHECK(outcome IN ('saved','dropped')),
  ms INTEGER NOT NULL,
  record_kind TEXT,
  record_id TEXT
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS groups (
  group_id INTEGER PRIMARY KEY AUTOINCREMENT,
  field INTEGER NOT NULL,
  leader_key BLOB NOT NULL UNIQUE,
  leader_text INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS members (
  text_key BLOB PRIMARY KEY,
  group_id INTEGER NOT NULL,
  alike REAL
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS members_group ON members(group_id);
"""
ABOUT = ('Notes from earlier chats of this project that never became lasting memory, grouped when they say the same '
         'thing, most-said first. History, not instructions. To save one: copy its text word for word into your next '
         'checkpoint (user_constraints for something the person said as a rule or decided, evidence for a fact, '
         'open_questions for work still owed), then run a tidy-up pass on that checkpoint and promote or propose it; '
         'reject it there when it is not worth keeping. One you only want to save needs no pass: name it in that '
         'checkpoint\'s "remember", word for word. A group leaves this list once a note with its text is saved or dropped.')


def path(memory):
    return os.path.join(os.fspath(memory), 'runtime', NAME)


def _index_module():
    try:
        import memory_v72_checkpoint_index as index
    except ImportError:          # loaded by its path (the control panel): its neighbour is loaded the same way
        import importlib.util
        import sys
        name = 'pm801_catch_up_index'
        if name not in sys.modules:
            spec = importlib.util.spec_from_file_location(
                name, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'memory_v72_checkpoint_index.py'))
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            spec.loader.exec_module(module)
        index = sys.modules[name]
    return index


def _uri(file, mode):
    from urllib.parse import quote
    return 'file:' + quote(os.path.abspath(file), safe='/') + '?mode=' + mode


def _companions(file):
    return (file, file + '-wal', file + '-shm', file + '-journal')


def reset(memory):
    gone = True
    for item in _companions(path(memory)):
        try:
            os.unlink(item)
        except FileNotFoundError:
            pass
        except OSError:
            gone = False
    return gone


def _connect(file, mode, timeout):
    conn = sqlite3.connect(_uri(file, mode), uri=True, timeout=timeout, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def _attach_index(conn, memory):
    """The checkpoint index, read-only, beside this file's tables. False when there is none to read."""
    index = _index_module()
    file = index.path(memory)
    if not os.path.isfile(file) or os.path.islink(file):
        return False
    conn.execute('ATTACH DATABASE ? AS idx', (_uri(file, 'ro'),))
    ready = conn.execute("SELECT 1 FROM idx.sqlite_master WHERE type='table' AND name='texts'").fetchone() is not None
    return ready and conn.execute("SELECT value FROM idx.meta WHERE key='format'").fetchone()[0] == str(index.FORMAT)


def open_read(memory, timeout=0.5):
    file = path(memory)
    if not os.path.isfile(file) or os.path.islink(file):
        return None
    conn = _connect(file, 'ro', timeout)
    try:
        conn.execute('PRAGMA query_only=1')
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='groups'").fetchone() is None:
            conn.close()
            return None
        if not _attach_index(conn, memory):
            conn.close()
            return None
        return conn
    except Exception:
        conn.close()
        raise


def open_write(memory, project_id, store_epoch, timeout=2.0):
    """Open for writing, creating the file (private) when missing. A file of another project, store epoch or
    format, or one SQLite cannot read, is started again."""
    file = path(memory)
    if not os.path.isdir(os.path.dirname(file)) or os.path.islink(file):
        return None
    for attempt in (1, 2):
        if not os.path.exists(file):
            os.close(os.open(file, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600))
        conn = _connect(file, 'rw', timeout)
        try:
            conn.execute('PRAGMA journal_mode=WAL')
            conn.executescript(SCHEMA)
            meta = {row[0]: row[1] for row in conn.execute('SELECT key, value FROM meta')}
            mine = {'format': str(FORMAT), 'project_id': str(project_id), 'store_epoch': str(store_epoch)}
            if not meta:
                conn.executemany('INSERT INTO meta(key, value) VALUES (?, ?)', list(mine.items()))
            elif any(meta.get(key) != value for key, value in mine.items()):
                raise sqlite3.DatabaseError('other owner or format')
            return conn
        except sqlite3.DatabaseError:
            conn.close()
            if attempt == 2 or not reset(memory):
                return None
    return None


def _meta(conn, key, default=None):
    row = conn.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone()
    return row[0] if row else default


def _set_meta(conn, key, value):
    conn.execute('INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                 (key, str(value)))


@contextlib.contextmanager
def _write(conn):
    conn.execute('BEGIN IMMEDIATE')
    try:
        yield
        conn.execute('COMMIT')
    except BaseException:
        with contextlib.suppress(Exception):
            conn.execute('ROLLBACK')
        raise


# ------------------------------------------------------------------------------------- what is already dealt with

def _final_notes(core, mark):
    """From the note ledger (read-only): notes that reached a final state at or after `mark`, oldest first, as
    (text key, outcome, time, record kind, record id)."""
    index = _index_module()
    with core.connection(plane='continuity', maintenance=True) as store:
        core._assert_continuity(store)
        exists = lambda name: store.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
        if not exists('pm65_consolidation_items'):
            return []
        carried = (' AND NOT (i.disposition=\'superseded\' AND i.record_refs_json IS NULL AND i.origin_key IN '
                   '(SELECT origin_key FROM pm65_consolidation_lineage))') if exists('pm65_consolidation_lineage') else ''
        rows = store.execute(
            "SELECT i.entry_json, i.disposition, i.record_refs_json, i.updated_ms FROM pm65_consolidation_items i "
            "WHERE i.category='candidate' AND i.disposition IN ('promoted','read_back','rejected','superseded') "
            'AND i.updated_ms>=?' + carried + ' ORDER BY i.updated_ms LIMIT ?', (mark, LEDGER_BATCH)).fetchall()
    out = []
    for row in rows:
        try:
            text = json.loads(row['entry_json'])
        except ValueError:
            text = None
        if isinstance(text, dict):
            text = text.get('summary')
        key = index.text_key(text.strip()) if isinstance(text, str) and text.strip() else None
        refs = json.loads(row['record_refs_json']) if row['record_refs_json'] else []
        ref = refs[0] if refs and isinstance(refs[0], dict) else {}
        out.append((key, 'saved' if refs else FINAL[row['disposition']], row['updated_ms'], ref.get('kind'), ref.get('id')))
    return out


def _remembered(core, mark):
    """8.1.0: what checkpoint calls saved with "remember" at or after `mark` (from the saves' own receipts, read-only),
    in the same form: the record's sentence, and its longer text when it has one."""
    index = _index_module()
    from memory_v801_tidy_up import TIDY_OUTPUT
    with core.connection(maintenance=True) as store:
        rows = store.execute(
            'SELECT c.committed_at_ms, c.result_json FROM pm_commits c JOIN pm_request_actions a ON a.operation_id=c.operation_id AND '
            "a.store_epoch=c.store_epoch WHERE c.operation_type='commit_memory' AND a.output_refs_json=? AND c.committed_at_ms>=? "
            'ORDER BY c.committed_at_ms LIMIT ?', (json.dumps([TIDY_OUTPUT]), mark, LEDGER_BATCH)).fetchall()
        out = []
        for row in rows:
            for ref in json.loads(row['result_json']).get('records') or []:
                saved = store.execute('SELECT payload_json FROM pm_versions WHERE kind=? AND record_id=? AND version=?',
                                      (ref['kind'], ref['id'], ref['version'])).fetchone()
                content = (json.loads(saved[0]).get('content') if saved else None) or {}
                for text in {content.get(name) for name in ('summary', 'description', 'details', 'body')}:
                    if isinstance(text, str) and text.strip():
                        out.append((index.text_key(text.strip()), 'saved', row['committed_at_ms'], ref['kind'], ref['id']))
    return out, len(rows) == LEDGER_BATCH


def _sync_ledger(core, conn, ends):
    """Notes that reached a final state in a chat's own tidy-up (became a record, were rejected or superseded):
    their texts are dealt with, in whichever chat that happened. Reads the note ledger; changes only this file."""
    mark = int(_meta(conn, 'ledger_ms', '0'))
    rows = _final_notes(core, mark)
    added, high = 0, mark
    with _write(conn):
        for key, outcome, ms, kind, record_id in rows:
            if time.monotonic() >= ends:
                break
            high = max(high, ms)
            if key is None:
                continue
            conn.execute('INSERT INTO handled(text_key, outcome, ms, record_kind, record_id) VALUES (?,?,?,?,?) '
                         'ON CONFLICT(text_key) DO UPDATE SET outcome=CASE WHEN excluded.outcome=\'saved\' THEN \'saved\' '
                         'ELSE handled.outcome END, ms=MAX(handled.ms, excluded.ms), '
                         'record_kind=COALESCE(excluded.record_kind, handled.record_kind), '
                         'record_id=COALESCE(excluded.record_id, handled.record_id)',
                         (key, outcome, ms, kind, record_id))
            added += 1
        # A full batch at one instant would never move on: step past it.
        _set_meta(conn, 'ledger_ms', high + 1 if len(rows) == LEDGER_BATCH and high == mark else high)
    mark = int(_meta(conn, 'remembered_ms', '0'))
    rows, full = _remembered(core, mark)
    high = max([mark] + [row[2] for row in rows])
    if rows:
        with _write(conn):
            conn.executemany("INSERT INTO handled(text_key, outcome, ms, record_kind, record_id) VALUES (?,?,?,?,?) ON CONFLICT(text_key) DO "
                             "UPDATE SET outcome='saved', ms=MAX(handled.ms, excluded.ms), record_kind=excluded.record_kind, "
                             'record_id=excluded.record_id', rows)
            _set_meta(conn, 'remembered_ms', high + 1 if full and high == mark else high)
    return added + len(rows)


# --------------------------------------------------------------------------------------------------- the groups

def _codes():
    index = _index_module()
    return [index.CODES[field] for field in FIELDS]


def _alike(a, b):
    """Cosine of two stored int8 search vectors (the checkpoint index's own packing)."""
    if not a['norm'] or not b['norm'] or a['dimension'] != b['dimension'] or a['encoding'] != 'int8' or b['encoding'] != 'int8':
        return 0.0
    dot = (sum(map(operator.mul, a['vector'], b['vector'])) - 128 * a['bsum'] - 128 * b['bsum'] + a['dimension'] * 16384)
    return dot * a['scale'] * b['scale'] / (a['norm'] * b['norm'])


def _group(conn, ends, same=SAME_MEANING):
    """Give texts that have no group yet one: the group whose first text means the same (search vectors), else a
    group of their own. Most-said texts first, so they lead. A text whose vector the index is still to make waits,
    unless the index makes none at all."""
    codes = _codes()
    marks = ','.join('?' for _ in codes)
    model = conn.execute('SELECT model FROM idx.models ORDER BY model DESC LIMIT 1').fetchone()
    model = model[0] if model else None
    vectors_made = model is not None and conn.execute('SELECT 1 FROM idx.vectors WHERE model=? LIMIT 1', (model,)).fetchone()
    rows = conn.execute(
        'SELECT t.text_id, t.text_key, t.occurrences, MIN(o.field) AS field FROM idx.texts t '
        'JOIN idx.occurrences o ON o.text_id=t.text_id WHERE o.field IN (' + marks + ') AND t.chars<=? '
        'AND t.text_key NOT IN (SELECT text_key FROM members) GROUP BY t.text_id '
        'ORDER BY t.occurrences DESC, t.last_ms DESC LIMIT ?', (*codes, MAX_FEED_CHARS, TEXT_BATCH)).fetchall()
    if not rows:
        return 0, 0
    def vector(text_id):
        if model is None:
            return None
        row = conn.execute('SELECT dimension, encoding, scale, norm, bsum, vector FROM idx.vectors WHERE model=? AND text_id=?',
                           (model, text_id)).fetchone()
        return dict(row) if row else None
    leaders = {}                 # field -> [(group_id, vector)]
    def leaders_of(field):
        if field not in leaders:
            leaders[field] = []
            for group in conn.execute('SELECT group_id, leader_text FROM groups WHERE field=?', (field,)):
                v = vector(group['leader_text'])
                if v is not None:
                    leaders[field].append((group['group_id'], v))
        return leaders[field]
    grouped = waiting = 0
    with _write(conn):
        for row in rows:
            if time.monotonic() >= ends:
                break
            own = vector(row['text_id'])
            if own is None and vectors_made and conn.execute(
                    'SELECT 1 FROM idx.vector_skips WHERE model=? AND text_id=?', (model, row['text_id'])).fetchone() is None:
                waiting += 1           # its vector is still to come: grouped then
                continue
            best, best_alike = None, 0.0
            if own is not None:
                for group_id, lead in leaders_of(row['field']):
                    alike = _alike(own, lead)
                    if alike > best_alike:
                        best, best_alike = group_id, alike
            if best is None or best_alike < same:
                cursor = conn.execute('INSERT INTO groups(field, leader_key, leader_text) VALUES (?,?,?)',
                                      (row['field'], row['text_key'], row['text_id']))
                best, best_alike = cursor.lastrowid, None
                if own is not None:
                    leaders_of(row['field']).append((best, own))
            conn.execute('INSERT OR IGNORE INTO members(text_key, group_id, alike) VALUES (?,?,?)',
                         (row['text_key'], best, best_alike))
            grouped += 1
    return grouped, waiting


def step(core, memory, *, seconds=STEP_SECONDS):
    """One bounded step by the background chores. Counts and states only; never raises for a busy file."""
    started = time.monotonic()
    ends = started + seconds
    out = {'state': 'ready', 'handled_added': 0, 'grouped': 0, 'waiting_for_vectors': 0}
    conn = open_write(memory, core.request.get('project_id'), core.request.get('store_epoch'))
    if conn is None:
        return dict(out, state='unavailable')
    try:
        if not _attach_index(conn, memory):
            return dict(out, state='no_index')
        out['handled_added'] = _sync_ledger(core, conn, ends)
        alike = getattr(getattr(core, 'L', None), 'alike', None)      # 8.3.0: each search model has its own limit
        same = alike((getattr(core, 'embedding_config', None) or {}).get('model'), 'same') if alike else SAME_MEANING
        out['grouped'], out['waiting_for_vectors'] = _group(conn, ends, same)
        out['again_soon'] = out['grouped'] >= TEXT_BATCH - out['waiting_for_vectors'] and out['grouped'] > 0
        out.update(_numbers(conn))
    except sqlite3.OperationalError:
        out['state'] = 'busy'
    finally:
        conn.close()
    out['ms'] = int((time.monotonic() - started) * 1000)
    return out


# ------------------------------------------------------------------------------------------- numbers and the feed

WAITING = ('FROM groups g WHERE EXISTS (SELECT 1 FROM members m JOIN idx.texts t ON t.text_key=m.text_key '
           'WHERE m.group_id=g.group_id) AND NOT EXISTS (SELECT 1 FROM members m JOIN handled h ON h.text_key=m.text_key '
           'WHERE m.group_id=g.group_id)')


def _just_dealt_with(conn, core):
    """The groups a chat dealt with since the chores last ran: the note ledger is read afresh (read-only), so a
    catch-up never gets a group again that it has just saved or dropped. {group_id: field} of such waiting groups."""
    if core is None:
        return {}
    try:
        keys = [row[0] for row in _final_notes(core, int(_meta(conn, 'ledger_ms', '0'))) if row[0] is not None]
        keys += [row[0] for row in _remembered(core, int(_meta(conn, 'remembered_ms', '0')))[0]]
    except Exception:  # noqa: BLE001 - the list as the chores left it still serves
        return {}
    found = {}
    for start in range(0, len(keys), 400):
        part = keys[start:start + 400]
        for row in conn.execute('SELECT g.group_id, g.field ' + WAITING + ' AND g.group_id IN (SELECT group_id FROM members '
                                'WHERE text_key IN (' + ','.join('?' for _ in part) + '))', part):
            found[row[0]] = row[1]
    return found


def _numbers(conn, core=None):
    index = _index_module()
    names = {index.CODES[field]: field for field in FIELDS}
    by_field = {field: 0 for field in FIELDS}
    for row in conn.execute('SELECT g.field, COUNT(*) ' + WAITING + ' GROUP BY g.field'):
        if row[0] in names:
            by_field[names[row[0]]] = row[1]
    fresh = _just_dealt_with(conn, core)
    for field in fresh.values():
        if field in names and by_field[names[field]] > 0:
            by_field[names[field]] -= 1
    return {'notes_waiting': sum(by_field.values()), 'waiting_by_field': by_field,
            'groups': conn.execute('SELECT COUNT(*) FROM groups').fetchone()[0],
            'dealt_with': conn.execute('SELECT COUNT(*) FROM handled').fetchone()[0] + len(fresh)}


def numbers(memory, core=None):
    """For the control panel and health: how many grouped notes wait. {'ready': False} until the chores made the
    list. With a store reader (`core`) the count follows what chats did since the chores last ran."""
    try:
        conn = open_read(memory)
    except (sqlite3.Error, OSError):
        return {'ready': False}
    if conn is None:
        return {'ready': False}
    try:
        return dict(_numbers(conn, core), ready=True)
    except sqlite3.Error:
        return {'ready': False}
    finally:
        conn.close()


def texts(memory, groups, core=None):
    """8.3.0: {group: {'field', 'text', 'waits'}} for groups of the list, as feed() names and words them; one that is
    not in the list is missing. None when the list cannot be read."""
    index = _index_module()
    try:
        conn = open_read(memory)
    except (sqlite3.Error, OSError):
        conn = None
    if conn is None:
        return None
    try:
        names, out = {index.CODES[field]: field for field in FIELDS}, {}
        fresh = _just_dealt_with(conn, core)
        for key in groups:
            row = conn.execute('SELECT group_id, field, leader_text FROM groups WHERE leader_key=?', (bytes.fromhex(key),)).fetchone()
            body = _spoken(conn, row) if row is not None and row['field'] in names else None
            if body is None:
                continue
            waits = row['group_id'] not in fresh and conn.execute('SELECT 1 ' + WAITING + ' AND g.group_id=?', (row['group_id'],)).fetchone() is not None
            out[key] = {'field': names[row['field']], 'text': body[0], 'waits': waits}
        return out
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def _spoken(conn, row):
    """The text that speaks for a group: its first one, or, once that left the index (its checkpoints were pruned), another."""
    body = conn.execute('SELECT body FROM idx.bodies WHERE rowid=?', (row['leader_text'],)).fetchone()
    if body is None:
        other = conn.execute('SELECT t.text_id FROM members m JOIN idx.texts t ON t.text_key=m.text_key '
                             'WHERE m.group_id=? ORDER BY t.occurrences DESC LIMIT 1', (row['group_id'],)).fetchone()
        body = conn.execute('SELECT body FROM idx.bodies WHERE rowid=?', (other[0],)).fetchone() if other else None
    return body


NEAR_AT = 0.62               # a saved memory at least this alike is named beside a note (with a model's own scale: its "clash" less 0.18)
NEAR_RECORDS = 4000          # the newest memories that are compared


def near_records(core, memory, groups, most=2):
    """8.3.0: the saved memories closest in meaning to groups of the list: {group: [{'kind', 'id', 'status', 'summary', 'alike'}]}.
    So a chat sees at once what the project has already. Nothing without a search model's vectors for both sides."""
    model = str((getattr(core, 'embedding_config', None) or {}).get('model') or '')
    alike = getattr(getattr(core, 'L', None), 'alike', None)
    least = alike(model, 'clash') - 0.18 if alike else NEAR_AT
    conn = open_read(memory)
    if conn is None or not groups:
        return {}
    notes = {}
    try:
        newest = conn.execute('SELECT model FROM idx.models ORDER BY model DESC LIMIT 1').fetchone()
        for key in groups if newest else ():
            row = conn.execute('SELECT v.dimension, v.encoding, v.scale, v.norm, v.vector FROM groups g JOIN idx.vectors v ON v.text_id=g.leader_text '
                               'WHERE g.leader_key=? AND v.model=?', (bytes.fromhex(key), newest[0])).fetchone()
            if row is not None and row['encoding'] == 'int8' and row['norm']:
                notes[key] = (row['dimension'], [byte - 128 for byte in row['vector']], row['scale'] / row['norm'])
    finally:
        conn.close()
    if not notes:
        return {}
    import math
    from array import array
    width = next(iter(notes.values()))[0]
    best, records = {key: [] for key in notes}, {}
    with core.connection(maintenance=True) as store:
        rows = store.execute(
            'SELECT v.kind,v.record_id,v.record_version,v.vector,h.status FROM pm_vectors v JOIN pm_records h ON h.kind=v.kind AND '
            'h.record_id=v.record_id AND h.current_version=v.record_version WHERE v.model_id=? AND v.dimension=? AND h.deleted_at_ms IS NULL '
            "AND NOT (h.kind='task' AND h.authority='user_intent') AND h.kind IN ('decision','constraint','step','task','artifact') "
            'ORDER BY h.updated_at_ms DESC LIMIT ?', (model, width, NEAR_RECORDS)).fetchall()
        for row in rows:
            values = array('f')
            values.frombytes(bytes(row['vector']))
            norm = math.sqrt(sum(map(operator.mul, values, values)))
            if len(values) != width or not norm:
                continue
            for key, (_, note, factor) in notes.items():
                likeness = sum(map(operator.mul, note, values)) * factor / norm
                if likeness >= least:
                    best[key].append((round(likeness, 2), row['kind'], row['record_id'], row['record_version'], row['status']))
        for key, found in best.items():
            once = {}                                    # a memory can have vectors of two providers: its best one counts
            for item in sorted(found, key=lambda x: -x[0]):
                once.setdefault(item[1:3], item)
            best[key] = list(once.values())[:most]
            for _, kind, record_id, version, _ in best[key]:
                saved = store.execute('SELECT payload_json FROM pm_versions WHERE kind=? AND record_id=? AND version=?', (kind, record_id, version)).fetchone()
                content = (json.loads(saved[0]).get('content') or {}) if saved else {}
                records[kind, record_id] = str(content.get('summary') or content.get('title') or content.get('path') or '')[:240]
    return {key: [{'kind': kind, 'id': record_id, 'status': status, 'summary': records.get((kind, record_id), ''), 'alike': likeness}
                  for likeness, kind, record_id, _, status in found] for key, found in best.items() if found}


def feed(memory, limit=10, *, fields=FIELDS, skip=0, core=None):
    """The waiting groups, for a chat of this project: constraints first, most-said first. Read-only. `fields`:
    which kinds to serve (the caller leaves constraints out while the person's Review takes no more proposals).
    `skip`: how many groups to pass over from the top. `core`: a store reader, to leave out what a chat dealt with
    since the chores last ran."""
    index = _index_module()
    try:
        conn = open_read(memory)
    except (sqlite3.Error, OSError):
        conn = None
    if conn is None:
        return {'ready': False, 'about': ABOUT, 'items': [], 'notes_waiting': None}
    try:
        names = {index.CODES[field]: field for field in FIELDS}
        rank = 'CASE g.field ' + ' '.join('WHEN %d THEN %d' % (index.CODES[field], n) for n, field in enumerate(FIELDS)) + ' ELSE 9 END'
        served = [index.CODES[field] for field in FIELDS if field in fields]
        if not served:
            return dict(_numbers(conn, core), ready=True, about=ABOUT, items=[])
        fresh = _just_dealt_with(conn, core)
        limit, skip = max(1, min(int(limit), 25)), max(0, int(skip))
        only = ' AND g.field IN (' + ','.join(str(code) for code in served) + ')'
        rows = conn.execute(
            'SELECT g.group_id, g.field, g.leader_key, g.leader_text, '
            '(SELECT COALESCE(SUM(t.occurrences),0) FROM members m JOIN idx.texts t ON t.text_key=m.text_key WHERE m.group_id=g.group_id) AS said, '
            '(SELECT MAX(t.last_ms) FROM members m JOIN idx.texts t ON t.text_key=m.text_key WHERE m.group_id=g.group_id) AS last_ms, '
            '(SELECT COUNT(*) FROM members m WHERE m.group_id=g.group_id) AS texts ' + WAITING + only +
            ' ORDER BY ' + rank + ', said DESC, last_ms DESC, g.group_id LIMIT ?', (limit + skip + len(fresh),)).fetchall()
        rows = [row for row in rows if row['group_id'] not in fresh][skip:skip + limit]
        items = []
        for row in rows:
            body = _spoken(conn, row)
            if body is None:
                continue
            also = [found[0][:300] for found in conn.execute(
                'SELECT b.body FROM members m JOIN idx.texts t ON t.text_key=m.text_key JOIN idx.bodies b ON b.rowid=t.text_id '
                'WHERE m.group_id=? AND t.text_id!=? ORDER BY t.occurrences DESC LIMIT 2', (row['group_id'], row['leader_text']))]
            field = names.get(row['field'], 'evidence')
            items.append({'group': bytes(row['leader_key']).hex(), 'field': field, 'kind': index.LABELS[field],
                          'text': body[0], 'said': int(row['said'] or 0), 'last': index._date(row['last_ms']) if row['last_ms'] else None,
                          'texts': row['texts'], **({'also_said_as': also} if also else {})})
        return dict(_numbers(conn, core), ready=True, about=ABOUT, items=items)
    except sqlite3.Error:
        return {'ready': False, 'about': ABOUT, 'items': [], 'notes_waiting': None}
    finally:
        conn.close()
