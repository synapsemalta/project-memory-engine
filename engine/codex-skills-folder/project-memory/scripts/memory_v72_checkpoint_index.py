# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.2: every checkpoint is searchable in full, as history.

A checkpoint holds what a chat was doing when it was saved: its objective, the step it was on and the
one it finished, what it would do next, the person's constraints, evidence, hunches, open questions,
notes and test state. Until 7.2 search read only the newest 200 checkpoints, three of those fields, by
keywords. This index makes every checkpoint the project still keeps searchable, every text field, by
words and by meaning.

It is its own file, runtime/checkpoint-index.sqlite, beside the continuity store, and holds only what
the checkpoints there already hold: each distinct text once (checkpoints repeat a lot from one to the
next), where it appeared, and its search vector from the project's own search model. So it can always
be rebuilt from them: backups, Setup's update copies and Move leave it out, and an index that is
damaged or belongs to another project or store epoch is simply started again.

Filled by the background chores (memory_v65_background), a little at a time, newest first. The text
part needs no model. Vectors are made only while the search model is loaded anyway (never starting a
load) and only by a search service on this computer, so checkpoint text never leaves it. Search
(memory_v62_search) reads the index after the saved knowledge and labels what it finds as history: the
date, the task and the checkpoint it came from, never a rule, a decision or a current instruction. The
90-day clean-up removes what it prunes from the index too, and search never returns a checkpoint that
is gone.

Everything this module reports about its work is counts, states, codes and times: no checkpoint text.
"""
from __future__ import annotations

import array
import contextlib
import hashlib
import heapq
import ipaddress
import json
import math
import operator
import os
from pathlib import Path
import re
import sqlite3
import struct
import time
import unicodedata
from urllib.parse import quote, urlsplit

FORMAT = 1
NAME = 'checkpoint-index.sqlite'
# Search vectors are kept at 1 byte per number (int8 with a scale per vector): 1 KB per entry for the
# 1,024-number 0.6B model instead of 4 KB. Kept because search found the same things with them (7.2
# entry-size test, FINDINGS-6.6.8 "7.2.0"); 'f32le' entries are still read.
ENCODING = 'int8'
FIELDS = (('user_constraints', 'your constraint'), ('last_completed', 'completed step'), ('evidence', 'evidence'),
          ('objective', 'objective'), ('current_subtask', 'working on'), ('exact_next_action', 'next step'),
          ('open_questions', 'open question'), ('provisional_hypotheses', 'hunch'), ('notes', 'note'),
          ('test_state', 'test state'))
LABELS = dict(FIELDS)
CODES = {field: code for code, (field, _) in enumerate(FIELDS)}
MAX_ENTRIES_PER_FIELD = 200
MAX_TEXT_CHARS = 4000          # a longer text keeps its start (checkpoint fields are rarely over 1,000)
EMBED_CHARS = 2000             # what the search model reads of one text
SNIPPET_CHARS = 500            # what a search result shows of one text
STEP_SECONDS = 4.0             # one background step (the text part of thousands of checkpoints takes about 1 s)
MIN_STEP_SECONDS = 0.3
READ_BATCH = 100               # checkpoints read and indexed per short write
FIRST_EMBED_BATCH, MAX_EMBED_BATCH = 4, 16
TIME_MARGIN = 1.6              # an embedding request is sized to take at most 1/1.6 of the time left
KEYWORD_CANDIDATES = 200
SEARCH_SECONDS = 1.5           # the most one search spends comparing vectors (newest first)
SIGN_ABOVE = 1500              # 8.1.0: with more vectors than this the likely ones are picked by their signs first
SIGN_CANDIDATES = 1000         # and so many of them are then compared in full (99 of the 100 likeliest are among them)
SAMPLE = 300                   # 8.3.0: texts that say what the average likeness is, when not all are compared
SIGN_SHARE = 0.15              # but only when both signs are common in the question's vector (a model without negative numbers)
SIGN_BATCH = 2000
SIGNS_SCHEMA = ('CREATE TABLE IF NOT EXISTS signs (text_id INTEGER NOT NULL, model INTEGER NOT NULL, sign BLOB NOT NULL, '
                'PRIMARY KEY (model, text_id)) WITHOUT ROWID')
PER_CHECKPOINT = 2             # results from one checkpoint, at most
OCCURRENCES_CHECKED = 20
STOP_WORDS = frozenset('''the and for with that this from what when where which into about have has had was were are
    you your our out not but any all can did does how why who its use used using then than them they their there
    been being also just like over under after before more most such only same other some each very will would could
    should may might must shall per via onto upon off'''.split())

ABOUT = ('What checkpoints saved in this project\'s chats said at the time, found by words and by meaning across '
         'all of them. History only: not rules, not decisions and not current instructions, and possibly out of '
         'date. The current request, rules and decisions come from capture and prepare_context. Check anything '
         'here against current files and records before relying on it.')
NOT_READY = ('Checkpoint search is still being prepared by the background chores, which run while Codex, Claude Code '
             'or Cowork save in this project and read every checkpoint once, newest first. Until then older '
             'checkpoints may be missing from this search.')
# Why the background chores cannot prepare it for this project (memory_v65_background._run skips them): said
# plainly instead of "being prepared", which would never end (7.2 review, finding 1).
BLOCKED = {
    'chores_off': ('Checkpoint search cannot be prepared for this project: its background chores are off (continuity '
                   'background_chores_enabled), so older checkpoints are not searched.'),
    'jobs_off': ('Checkpoint search cannot be prepared for this project: its background jobs are off (memory_interface '
                 'jobs), so older checkpoints are not searched.'),
    'offline_copy': ('Checkpoint search cannot be prepared here: this memory is kept as an offline copy, which the '
                     'background chores never open in place, so older checkpoints are not searched.'),
}

# Small on disk: a checkpoint, a field and a search model are numbers inside the index, and a text's key
# is 16 bytes of its SHA-256 (the text part of 1,824 real checkpoints, 7,418 distinct texts: about 4 MB).
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS sources (
  source_id INTEGER PRIMARY KEY,
  checkpoint_id TEXT NOT NULL UNIQUE,
  payload_sha256 TEXT NOT NULL,
  created_ms INTEGER NOT NULL,
  task_id TEXT,
  app TEXT,
  state TEXT NOT NULL CHECK(state IN ('indexed','unverified','other_project')),
  texts INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS sources_created ON sources(state, created_ms);
CREATE TABLE IF NOT EXISTS texts (
  text_id INTEGER PRIMARY KEY AUTOINCREMENT,
  text_key BLOB NOT NULL UNIQUE,
  chars INTEGER NOT NULL,
  first_ms INTEGER NOT NULL,
  last_ms INTEGER NOT NULL,
  occurrences INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS texts_last ON texts(last_ms);
CREATE TABLE IF NOT EXISTS occurrences (
  source_id INTEGER NOT NULL,
  field INTEGER NOT NULL,
  ordinal INTEGER NOT NULL,
  text_id INTEGER NOT NULL,
  created_ms INTEGER NOT NULL,
  PRIMARY KEY (source_id, field, ordinal)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS occurrences_text ON occurrences(text_id, created_ms);
CREATE TABLE IF NOT EXISTS models (model INTEGER PRIMARY KEY, model_key TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS vectors (
  text_id INTEGER NOT NULL,
  model INTEGER NOT NULL,
  dimension INTEGER NOT NULL,
  encoding TEXT NOT NULL CHECK(encoding IN ('int8','f32le')),
  scale REAL NOT NULL,
  norm REAL NOT NULL,
  bsum INTEGER NOT NULL,
  vector BLOB NOT NULL,
  PRIMARY KEY (model, text_id)
);
CREATE INDEX IF NOT EXISTS vectors_text ON vectors(text_id);
CREATE TABLE IF NOT EXISTS vector_skips (
  text_id INTEGER NOT NULL,
  model INTEGER NOT NULL,
  PRIMARY KEY (model, text_id)
) WITHOUT ROWID;
"""
FTS_SCHEMA = "CREATE VIRTUAL TABLE IF NOT EXISTS bodies USING fts5(body, tokenize = 'porter unicode61')"
PLAIN_SCHEMA = 'CREATE TABLE IF NOT EXISTS bodies (text_id INTEGER PRIMARY KEY, body TEXT NOT NULL)'


class Unavailable(Exception):
    """The index cannot be used now (a code, never text from it)."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


# ---------------------------------------------------------------------------------------------- helpers
def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _digest(value):
    return hashlib.sha256((value if isinstance(value, bytes) else _canonical(value).encode('utf-8'))).hexdigest()


def text_key(text):
    """Texts that differ only in case or spacing are one entry (16 bytes of the SHA-256 of the folded text)."""
    return hashlib.sha256(' '.join(text.casefold().split()).encode('utf-8')).digest()[:16]


def _ts_ms(text):
    from datetime import datetime, timezone
    try:
        value = datetime.fromisoformat(str(text).replace('Z', '+00:00'))
    except (TypeError, ValueError, OverflowError):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    try:
        return int(value.timestamp() * 1000)
    except (OverflowError, OSError, ValueError):
        return None


def _date(ms):
    from datetime import datetime, timezone
    if type(ms) is not int:
        return None
    try:
        return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime('%Y-%m-%d')
    except (OverflowError, OSError, ValueError):
        return None


def _app(host_session_key):
    prefix = str(host_session_key or '').split(':', 1)[0]
    return prefix if re.fullmatch(r'[a-z0-9-]{1,24}', prefix) else 'other'


ACCENTED = re.compile('[\u00c0-\u024f\u1e00-\u1eff]')


def _without_accent(found):
    parts = unicodedata.normalize('NFD', found[0])
    return parts[0] if len(parts) == 2 and parts[0].isascii() else found[0]


def words_in(text):
    """The words of a text in small letters, in any language. 8.1.0: a word used to be cut at every letter that is not
    plain English, so it was never found. A letter with one accent counts as the plain letter, as in the word indexes."""
    text = str(text).lower()
    if not text.isascii():
        text = ACCENTED.sub(_without_accent, unicodedata.normalize('NFC', text))
    return re.findall(r'\w+', text)


def terms(query):
    return [w for w in dict.fromkeys(words_in(query)) if len(w) >= 3 and w not in STOP_WORDS][:24]


def model_key(identity):
    """The search model a vector comes from: the engine's provider identity (model, revision, the
    service's address, settings generation), so another model's vectors never match."""
    return _digest(identity)


def local_endpoint(endpoint):
    """True for a search service on this computer (loopback): checkpoint text is never sent elsewhere."""
    try:
        host = urlsplit(str(endpoint)).hostname
    except ValueError:
        return False
    if not host:
        return False
    if host.lower() == 'localhost':
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def extract(payload):
    """(field, ordinal, text) for every text a checkpoint holds, in a fixed order. Lists of small
    records (evidence written as {"summary": ...}) give their summary; paths and IDs are left out."""
    out = []
    for field, _ in FIELDS:
        value = payload.get(field)
        entries = value if isinstance(value, list) else [value]
        for ordinal, entry in enumerate(entries[:MAX_ENTRIES_PER_FIELD]):
            if isinstance(entry, dict):
                entry = entry.get('summary')
            if not isinstance(entry, str):
                continue
            text = entry.strip()
            if text:
                out.append((field, ordinal, text))
    return out


def pack(vector, encoding=ENCODING):
    """(bytes, scale, norm, byte sum) of one vector. int8: each number as round(x / scale) in -127..127,
    stored +128 as one unsigned byte, scale = the largest |x| / 127; norm is the stored vector's own."""
    values = [float(x) for x in vector]
    if not values or not all(math.isfinite(x) for x in values):
        raise Unavailable('INVALID_VECTOR')
    if encoding == 'f32le':
        norm = math.sqrt(math.fsum(x * x for x in values))
        return struct.pack('<%df' % len(values), *values), 1.0, norm, 0
    peak = max(abs(x) for x in values) or 1.0
    scale = peak / 127.0
    data = bytes(max(-127, min(127, int(round(x / scale)))) + 128 for x in values)
    norm = math.sqrt(math.fsum(((b - 128) * scale) ** 2 for b in data))
    return data, scale, norm, sum(data)


_BIT = bytes(48 + (value >= 128) for value in range(256))      # a stored int8 entry (+128): '1' when it is not negative


def signs(data):
    """8.1.0: one bit per number of a stored int8 vector, whether it is negative or not (128 bytes for 1,024 numbers).
    Two texts alike in meaning differ in few of these bits, and counting differing bits is some hundred times faster
    than comparing the vectors, so a large project's search by meaning picks its candidates this way."""
    bits = bytes(data).translate(_BIT)
    return int(bits, 2).to_bytes((len(bits) + 7) // 8, 'big')


def _ones(value):
    return value.bit_count() if hasattr(value, 'bit_count') else bin(value).count('1')


class Query:
    """A search question's vector, ready to compare with stored entries of either encoding."""

    def __init__(self, vector):
        self.values = [float(x) for x in vector]
        self.dimension = len(self.values)
        self.norm = math.sqrt(math.fsum(x * x for x in self.values)) or 1.0
        self.bytes, self.scale, self.qnorm, self.bsum = pack(self.values, 'int8')
        self.f32 = struct.Struct('<%df' % self.dimension)

    def cosine(self, encoding, data, scale, norm, bsum):
        if not norm:
            return 0.0
        if encoding == 'int8':
            d = self.dimension
            dot = sum(map(operator.mul, self.bytes, data)) - 128 * bsum - 128 * self.bsum + d * 16384
            return dot * self.scale * scale / ((self.qnorm or 1.0) * norm)
        return sum(map(operator.mul, self.values, self.f32.unpack(data))) / (self.norm * norm)


def path(memory):
    return os.path.join(os.fspath(memory), 'runtime', NAME)


def _uri(file):
    # As the engine opens its own stores read-only (memory_db), which works for every Windows path form
    # (drive, UNC, \\?\ long paths); Path.as_uri() gives those a host part SQLite refuses (7.2 review, 7).
    return 'file:' + quote(os.path.abspath(file), safe='/') + '?mode=ro'


def _companions(file):
    return (file, file + '-wal', file + '-shm', file + '-journal')


def size_bytes(memory):
    total = 0
    for item in _companions(path(memory)):
        try:
            total += os.path.getsize(item)
        except OSError:
            pass
    return total


def reset(memory):
    """Start the index again (it is derived): remove its file and companions. True when it is gone."""
    gone = True
    for item in _companions(path(memory)):
        try:
            os.remove(item)
        except FileNotFoundError:
            pass
        except OSError:
            gone = False
    return gone


# ---------------------------------------------------------------------------------------------- the file
class Index:
    """One open index. Writes are short explicit transactions; reads never write."""

    def __init__(self, conn, file, writable):
        self.conn, self.file, self.writable = conn, file, writable
        self.fts = conn.execute("SELECT sql FROM sqlite_master WHERE name='bodies'").fetchone()
        self.fts = bool(self.fts and 'fts5' in (self.fts[0] or '').lower())

    # opening
    @classmethod
    def open_read(cls, memory, timeout=0.5):
        file = path(memory)
        if not os.path.isfile(file) or os.path.islink(file):
            return None
        conn = sqlite3.connect(_uri(file), uri=True, timeout=timeout, isolation_level=None, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute('PRAGMA query_only=1')
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone() is None:
                raise Unavailable('NOT_READY')
            index = cls(conn, file, False)
            if index.meta('format') != str(FORMAT):
                raise Unavailable('OTHER_FORMAT')
            return index
        except Exception:
            conn.close()
            raise

    @classmethod
    def open_write(cls, memory, project_id, store_epoch, timeout=2.0):
        """Open for writing, creating the file (private) when missing. An index of another project, store
        epoch or format, or one SQLite cannot read, is started again; one held by a writer longer than
        `timeout` raises sqlite3.OperationalError (busy) and is left alone."""
        file = path(memory)
        folder = os.path.dirname(file)
        if not os.path.isdir(folder):
            raise Unavailable('NO_RUNTIME_FOLDER')
        if os.path.islink(file):
            raise Unavailable('UNSAFE_PATH')
        for attempt in (1, 2):
            if not os.path.exists(file):
                try:
                    os.close(os.open(file, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600))
                except FileExistsError:
                    pass
            conn = sqlite3.connect(file, timeout=timeout, isolation_level=None, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            try:
                index = cls._prepare(conn, file, project_id, store_epoch)
                return index
            except sqlite3.OperationalError as error:
                conn.close()
                if 'locked' in str(error).lower() or 'busy' in str(error).lower():
                    raise
                if attempt == 2 or not reset(memory):
                    raise Unavailable('UNREADABLE')
            except (sqlite3.DatabaseError, Unavailable):
                conn.close()
                if attempt == 2 or not reset(memory):
                    raise Unavailable('UNREADABLE')
        raise Unavailable('UNREADABLE')

    @classmethod
    def _prepare(cls, conn, file, project_id, store_epoch):
        try:
            conn.execute('PRAGMA journal_mode=WAL')
        except sqlite3.DatabaseError:
            pass                            # the default journal still works, readers wait for writers
        conn.execute('PRAGMA synchronous=NORMAL')
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
        if 'meta' in names:
            meta = {row[0]: row[1] for row in conn.execute('SELECT key, value FROM meta')}
            same = (meta.get('format') == str(FORMAT) and meta.get('project_id') == project_id and
                    meta.get('store_epoch') == store_epoch)
            if not same:
                raise Unavailable('FOREIGN')   # another project, epoch or format: started again
            if 'vector_skips' not in names:
                # Made by an earlier 7.2 build: the two later parts of the same format are added.
                conn.execute('CREATE INDEX IF NOT EXISTS vectors_text ON vectors(text_id)')
                conn.execute('CREATE TABLE IF NOT EXISTS vector_skips (text_id INTEGER NOT NULL, model INTEGER NOT NULL, '
                             'PRIMARY KEY (model, text_id)) WITHOUT ROWID')
            if 'signs' not in names:
                conn.execute(SIGNS_SCHEMA)     # 8.1.0: an earlier release never reads it
            return cls(conn, file, True)
        conn.execute('BEGIN IMMEDIATE')
        try:
            conn.execute(SIGNS_SCHEMA)
            for statement in SCHEMA.split(';'):
                if statement.strip():
                    conn.execute(statement)
            try:
                conn.execute(FTS_SCHEMA)
            except sqlite3.OperationalError:
                conn.execute(PLAIN_SCHEMA)      # no FTS5 in this SQLite: keywords are matched in Python
            now = str(int(time.time() * 1000))
            conn.executemany('INSERT INTO meta(key, value) VALUES (?, ?)', [
                ('format', str(FORMAT)), ('project_id', project_id), ('store_epoch', store_epoch),
                ('created_at_ms', now), ('source_mark', '')])
            conn.execute('COMMIT')
        except BaseException:
            conn.execute('ROLLBACK')
            raise
        return cls(conn, file, True)

    def close(self):
        with contextlib.suppress(Exception):
            self.conn.close()

    def check_daily(self):
        """SQLite's quick check at most once a day; a damaged index raises sqlite3.DatabaseError."""
        now = int(time.time() * 1000)
        checked = self.meta('checked_at_ms')
        if checked and checked.isdigit() and 0 <= now - int(checked) < 86400000:
            return
        if self.conn.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
            raise sqlite3.DatabaseError('checkpoint index damaged')
        with self.write() as conn:
            conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('checked_at_ms', ?)", (str(now),))

    # small reads
    def meta(self, key):
        row = self.conn.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone()
        return row[0] if row else None

    @contextlib.contextmanager
    def write(self):
        self.conn.execute('BEGIN IMMEDIATE')
        try:
            yield self.conn
            self.conn.execute('COMMIT')
        except BaseException:
            with contextlib.suppress(Exception):
                self.conn.execute('ROLLBACK')
            raise

    def sources(self):
        return {row[0]: row[1] for row in self.conn.execute('SELECT checkpoint_id, payload_sha256 FROM sources')}

    def model(self, key, create=False):
        """The number a search model has in this index (None when it has none and `create` is false)."""
        row = self.conn.execute('SELECT model FROM models WHERE model_key=?', (key,)).fetchone()
        if row is not None or not create:
            return row[0] if row else None
        with self.write() as conn:
            conn.execute('INSERT OR IGNORE INTO models(model_key) VALUES (?)', (key,))
        return self.conn.execute('SELECT model FROM models WHERE model_key=?', (key,)).fetchone()[0]

    def signed(self, model):
        """8.1.0: how many texts have their signs for this model (0 with model None); None when the file has no such table."""
        try:
            return self.conn.execute('SELECT COUNT(*) FROM signs WHERE model=?', (model,)).fetchone()[0]
        except sqlite3.OperationalError:
            return None

    def body(self, text_id):
        row = self.conn.execute('SELECT body FROM bodies WHERE rowid=?', (text_id,)).fetchone()
        return row[0] if row else None

    # changes (inside write())
    def _drop_occurrences(self, conn, checkpoint_ids):
        """Remove these checkpoints' entries; texts no other checkpoint holds go with their vectors."""
        touched, signed = set(), self.signed(None) is not None
        for checkpoint_id in checkpoint_ids:
            source = conn.execute('SELECT source_id FROM sources WHERE checkpoint_id=?', (checkpoint_id,)).fetchone()
            if source is None:
                continue
            for row in conn.execute('SELECT text_id FROM occurrences WHERE source_id=?', (source[0],)).fetchall():
                touched.add(row[0])
            conn.execute('DELETE FROM occurrences WHERE source_id=?', (source[0],))
            conn.execute('DELETE FROM sources WHERE source_id=?', (source[0],))
        removed = 0
        for text_id in touched:
            span = conn.execute('SELECT COUNT(*), MIN(created_ms), MAX(created_ms) FROM occurrences WHERE text_id=?',
                                (text_id,)).fetchone()
            if span[0]:
                conn.execute('UPDATE texts SET occurrences=?, first_ms=?, last_ms=? WHERE text_id=?',
                             (span[0], span[1], span[2], text_id))
                continue
            conn.execute('DELETE FROM bodies WHERE rowid=?', (text_id,))
            conn.execute('DELETE FROM vectors WHERE text_id=?', (text_id,))
            conn.execute('DELETE FROM vector_skips WHERE text_id=?', (text_id,))
            if signed:
                conn.execute('DELETE FROM signs WHERE text_id=?', (text_id,))
            conn.execute('DELETE FROM texts WHERE text_id=?', (text_id,))
            removed += 1
        return removed

    def _add_checkpoint(self, conn, row, project_id):
        """Index one checkpoint read from the continuity store: (state, texts added)."""
        checkpoint_id = row['checkpoint_id']
        created = _ts_ms(row['created_ts']) or 0
        try:
            payload = json.loads(row['payload_json'])
            # A value strict JSON has no form for (an old NaN) cannot be checked against its hash: unverified.
            verified = type(payload) is dict and _digest(payload) == row['payload_sha256']
        except (TypeError, ValueError, RecursionError):
            payload, verified = None, False
        state = 'indexed'
        if not verified:
            state = 'unverified'           # never searched: its hash says it is not what was saved
        elif payload.get('project_id') not in (None, project_id):
            state = 'other_project'
        scope = payload.get('scope') if verified and isinstance(payload.get('scope'), dict) else {}
        task_id = scope.get('task_id') if isinstance(scope.get('task_id'), str) else None
        self._drop_occurrences(conn, [checkpoint_id])        # a checkpoint read again replaces its entries
        source = conn.execute('INSERT INTO sources(checkpoint_id, payload_sha256, created_ms, task_id, app, state, texts) '
                              'VALUES (?, ?, ?, ?, ?, ?, 0)', (checkpoint_id, row['payload_sha256'], created,
                                                              task_id[:128] if task_id else None, _app(row['host_session_key']),
                                                              state)).lastrowid
        if state != 'indexed':
            return state, 0
        added = count = 0
        for field, ordinal, text in extract(payload):
            key = text_key(text)
            found = conn.execute('SELECT text_id FROM texts WHERE text_key=?', (key,)).fetchone()
            if found is None:
                text_id = conn.execute('INSERT INTO texts(text_key, chars, first_ms, last_ms, occurrences) '
                                       'VALUES (?, ?, ?, ?, 0)', (key, len(text), created, created)).lastrowid
                conn.execute('INSERT INTO bodies(rowid, body) VALUES (?, ?)', (text_id, text[:MAX_TEXT_CHARS]))
                added += 1
            else:
                text_id = found[0]
            inserted = conn.execute('INSERT OR IGNORE INTO occurrences(source_id, field, ordinal, text_id, created_ms) '
                                    'VALUES (?, ?, ?, ?, ?)', (source, CODES[field], ordinal, text_id, created)).rowcount
            if inserted:
                count += 1
                conn.execute('UPDATE texts SET occurrences=occurrences+1, first_ms=MIN(first_ms, ?), last_ms=MAX(last_ms, ?) '
                             'WHERE text_id=?', (created, created, text_id))
        conn.execute('UPDATE sources SET texts=? WHERE source_id=?', (count, source))
        return state, added

    def _add_unreadable(self, conn, row):
        """A checkpoint whose payload could not be indexed: recorded as unverified (never searched, never read
        again until it changes), so one odd row cannot stop the rest of the index for good (7.2 review, 10)."""
        checkpoint_id = row['checkpoint_id']
        self._drop_occurrences(conn, [checkpoint_id])
        conn.execute('INSERT INTO sources(checkpoint_id, payload_sha256, created_ms, task_id, app, state, texts) '
                     "VALUES (?, ?, ?, NULL, NULL, 'unverified', 0)",
                     (checkpoint_id, str(row.get('payload_sha256') or ''), _ts_ms(row.get('created_ts')) or 0))
        return 'unverified', 0

    # vectors
    def pending(self, model, limit):
        # A text the model gave no usable vector for is skipped (vector_skips), never asked again.
        return self.conn.execute(
            'SELECT t.text_id, t.last_ms FROM texts t WHERE NOT EXISTS (SELECT 1 FROM vectors v WHERE v.model=? '
            'AND v.text_id=t.text_id) AND NOT EXISTS (SELECT 1 FROM vector_skips k WHERE k.model=? AND k.text_id=t.text_id) '
            'ORDER BY t.last_ms DESC, t.text_id DESC LIMIT ?', (model, model, limit)).fetchall()

    def pending_count(self, model):
        return self.conn.execute('SELECT COUNT(*) FROM texts t WHERE NOT EXISTS (SELECT 1 FROM vectors v '
                                 'WHERE v.model=? AND v.text_id=t.text_id) AND NOT EXISTS (SELECT 1 FROM vector_skips k '
                                 'WHERE k.model=? AND k.text_id=t.text_id)', (model, model)).fetchone()[0]

    def counts(self, key=None):
        conn = self.conn
        sources = {row[0]: row[1] for row in conn.execute('SELECT state, COUNT(*) FROM sources GROUP BY state')}
        first = conn.execute("SELECT MIN(created_ms), MAX(created_ms) FROM sources WHERE state='indexed'").fetchone()
        texts = conn.execute('SELECT COUNT(*) FROM texts').fetchone()[0]
        out = {'checkpoints_indexed': sources.get('indexed', 0), 'checkpoints_unverified': sources.get('unverified', 0),
               'checkpoints_other_project': sources.get('other_project', 0), 'texts': texts,
               'from_ms': first[0], 'to_ms': first[1], 'complete': self.meta('source_mark') not in (None, '')}
        if key is not None:
            model = self.model(key)
            out['texts_with_meaning'] = (conn.execute('SELECT COUNT(*) FROM vectors WHERE model=?', (model,)).fetchone()[0]
                                         if model is not None else 0)
        return out


# ---------------------------------------------------------------------------------------------- filling
def _settings(core):
    from memory_v65_config import parse
    values, _ = parse(core.L.read_config_block(str(core.directory), 'continuity'),
                      keys=('checkpoint_search_enabled', 'search_history_max_items'))
    return values


def _continuity_listing(core):
    """(meta, {checkpoint_id: (payload_sha256, created_ms)}, mark) in one read of the continuity store."""
    with core.connection(plane='continuity', maintenance=True) as conn:
        meta = core._assert_continuity(conn)
        count, high = conn.execute('SELECT COUNT(*), MAX(rowid) FROM checkpoints').fetchone()
        listing = {row[0]: (row[1], _ts_ms(row[2]) or 0) for row in
                   conn.execute('SELECT checkpoint_id, payload_sha256, created_ts FROM checkpoints')}
    return meta, listing, '%d:%d' % (count, high or 0)


def _continuity_mark(core):
    with core.connection(plane='continuity', maintenance=True) as conn:
        meta = core._assert_continuity(conn)
        count, high = conn.execute('SELECT COUNT(*), MAX(rowid) FROM checkpoints').fetchone()
    return meta, '%d:%d' % (count, high or 0), count


def _read_payloads(core, checkpoint_ids):
    marks = ','.join('?' for _ in checkpoint_ids)
    with core.connection(plane='continuity', maintenance=True) as conn:
        core._assert_continuity(conn)
        return [dict(row) for row in conn.execute(
            'SELECT checkpoint_id, host_session_key, payload_json, payload_sha256, created_ts FROM checkpoints '
            'WHERE checkpoint_id IN (' + marks + ')', list(checkpoint_ids))]


def _sized(per_text, left):
    if not per_text:
        return FIRST_EMBED_BATCH
    return max(1, min(MAX_EMBED_BATCH, int(left / (TIME_MARGIN * per_text))))


def sync(core, memory, *, seconds=STEP_SECONDS, model_loaded=False):
    """One bounded step of keeping the index in step with the continuity store; never raises.

    `core` is an engine core with the storage contract of an API-2 call and the store's project and
    epoch in core.request (the background chores' internal core). In order, while time is left: the
    checkpoints the store no longer holds leave the index; new ones are added, newest first; then,
    only when `model_loaded` (the search model is loaded now) and the search service is on this
    computer, the newest texts without a vector from the project's model get one, a few at a time,
    the model called outside every index transaction. Returns counts, states and codes only."""
    started = time.monotonic()
    ends = started + seconds
    out = {'state': 'error', 'checkpoints': None, 'added': 0, 'removed': 0, 'texts_added': 0,
           'texts_removed': 0, 'vectors_added': 0, 'vectors_left': None, 'meaning': None,
           'again_soon': False, 'error_code': None}

    def left():
        return ends - time.monotonic()
    try:
        if not _settings(core)['checkpoint_search_enabled']:
            out['state'] = 'switched_off'
            return out
        meta, mark, total = _continuity_mark(core)
        out['checkpoints'] = total
        index = Index.open_write(memory, meta.get('pm_project_id'), meta.get('pm_store_epoch'))
        try:
            index.check_daily()
            if index.meta('source_mark') != mark:
                meta, listing, mark = _continuity_listing(core)
                out['checkpoints'] = len(listing)
                known = index.sources()
                gone = [cid for cid, sha in known.items() if listing.get(cid, (None,))[0] != sha]
                removed_all = True
                for start in range(0, len(gone), READ_BATCH):
                    if left() < MIN_STEP_SECONDS:
                        removed_all = False         # the rest at the next step; search never shows them meanwhile
                        break
                    with index.write() as conn:
                        out['texts_removed'] += index._drop_occurrences(conn, gone[start:start + READ_BATCH])
                    out['removed'] += len(gone[start:start + READ_BATCH])
                todo = sorted((cid for cid, (sha, _) in listing.items() if known.get(cid) != sha),
                              key=lambda cid: (listing[cid][1], cid), reverse=True)
                done = 0
                for start in range(0, len(todo), READ_BATCH):
                    if left() < MIN_STEP_SECONDS:
                        break
                    rows = _read_payloads(core, todo[start:start + READ_BATCH])
                    with index.write() as conn:
                        for row in rows:
                            conn.execute('SAVEPOINT one_checkpoint')
                            try:
                                state, added = index._add_checkpoint(conn, row, meta.get('pm_project_id'))
                            except sqlite3.DatabaseError:
                                raise                       # the index itself: the whole batch waits
                            except Exception:  # noqa: BLE001 - one odd checkpoint, recorded and passed over
                                conn.execute('ROLLBACK TO one_checkpoint')
                                state, added = index._add_unreadable(conn, row)
                            conn.execute('RELEASE one_checkpoint')
                            out['added'] += state == 'indexed'
                            out['texts_added'] += added
                    done = start + READ_BATCH
                if removed_all and done >= len(todo):
                    with index.write() as conn:
                        conn.execute("UPDATE meta SET value=? WHERE key='source_mark'", (mark,))
                else:
                    out['again_soon'] = True
            out['meaning'] = _fill_vectors(core, index, out, left, model_loaded)
            if not _fill_signs(index, left):
                out['again_soon'] = True
            out['state'] = 'building' if out['again_soon'] else 'ready'
        finally:
            index.close()
    except sqlite3.OperationalError as error:
        busy = 'locked' in str(error).lower() or 'busy' in str(error).lower()
        out.update(state='busy' if busy else 'error', error_code='INDEX_BUSY' if busy else 'INDEX_ERROR', again_soon=busy)
    except sqlite3.DatabaseError:
        # Damaged: it is derived, so it is started again and the next step rebuilds it.
        out.update(state='reset' if reset(memory) else 'error', error_code='INDEX_DAMAGED', again_soon=True)
    except Unavailable as error:
        out.update(state='error', error_code=error.code)
    except Exception as error:  # noqa: BLE001 - recorded as a code, never raised
        code = str(getattr(error, 'code', None) or type(error).__name__)
        out.update(state='error', error_code=code if re.fullmatch(r'[A-Za-z0-9_]{1,40}', code) else 'ERROR')
    out['ms'] = int((time.monotonic() - started) * 1000)
    return out


def _model_loaded_now(core):
    """Whether the project's search model is loaded at this moment, asked again (Ollama's /api/ps, without the
    engine's one-minute "warm" memory): checked right before every batch, so the chores do not start a load
    when the model was unloaded since the step began (7.2 review, finding 8). An injected provider (tests,
    another service) counts as loaded."""
    if core.provider is not None:
        return True
    config = getattr(core, 'embedding_config', None) or {}
    legacy = core.L
    try:
        key = legacy._embed_key(config['endpoint'], config['model'])
        with legacy._EMBED_LOCK:
            legacy._EMBED_SEEN.pop(key, None)
        state, _ = legacy.embedding_model_state(config['endpoint'], config['model'])
    except Exception:  # noqa: BLE001 - not known to be loaded: no request
        return False
    return state == 'warm'


def _store_vectors(index, model, rows, vectors):
    with index.write() as conn:
        for row, vector in zip(rows, vectors):
            data, scale, norm, bsum = pack(vector)
            # Only for a text still there (the clean-up may have removed it meanwhile; ids are never reused).
            conn.execute('INSERT OR REPLACE INTO vectors(text_id, model, dimension, encoding, scale, norm, bsum, vector) '
                         'SELECT ?, ?, ?, ?, ?, ?, ?, ? WHERE EXISTS (SELECT 1 FROM texts WHERE text_id=?)',
                         (row['text_id'], model, len(vector), ENCODING, scale, norm, bsum, data, row['text_id']))
            if ENCODING == 'int8':
                conn.execute('INSERT OR REPLACE INTO signs(text_id, model, sign) SELECT ?, ?, ? WHERE EXISTS '
                             '(SELECT 1 FROM texts WHERE text_id=?)', (row['text_id'], model, signs(data), row['text_id']))


def _fill_signs(index, left):
    """8.1.0: the signs of vectors made before 8.1.0, a batch at a time while there is time. The model is not asked."""
    while left() > MIN_STEP_SECONDS:
        rows = index.conn.execute("SELECT v.text_id, v.model, v.vector FROM vectors v LEFT JOIN signs s ON s.model=v.model AND "
                                  "s.text_id=v.text_id WHERE s.text_id IS NULL AND v.encoding='int8' LIMIT ?", (SIGN_BATCH,)).fetchall()
        if not rows:
            return True
        with index.write() as conn:
            conn.executemany('INSERT OR REPLACE INTO signs(text_id, model, sign) VALUES (?,?,?)', [(r[0], r[1], signs(r[2])) for r in rows])
    return False


def _fill_vectors(core, index, out, left, model_loaded):
    """The vector part of sync(): the meaning state it ends in."""
    config = getattr(core, 'embedding_config', None) or {}
    if config.get('mode') == 'off':
        return 'off'
    if core.provider is None and not local_endpoint(config.get('endpoint')):
        return 'not_local'                  # checkpoint text never goes to a service on another computer
    identity = core._provider_identity()
    model = index.model(model_key(identity), create=True)
    pending = index.pending_count(model)
    out['vectors_left'] = pending
    if not pending:
        _retire_other_models(index, model)
        return 'ready'
    if not (model_loaded or core.provider is not None):
        return 'model_not_loaded'            # never starts a load; a later step does them
    per_text = None
    stopped = None
    while left() > MIN_STEP_SECONDS:
        rows = index.pending(model, _sized(per_text, left()))
        if not rows:
            break
        if not _model_loaded_now(core):
            stopped = 'model_not_loaded'      # unloaded meanwhile: a request now would load it
            break
        bodies = [(index.body(row['text_id']) or '')[:EMBED_CHARS] for row in rows]
        core.deadline = time.monotonic() + max(0.2, left())
        began = time.monotonic()
        try:
            vectors = core._provider_embed(bodies, identity)
        except Exception as error:  # noqa: BLE001 - the model did not answer in time: the rest waits
            code = str(getattr(error, 'code', None) or 'PROVIDER_UNAVAILABLE')[:40]
            out['error_code'] = code
            if code == 'PROVIDER_INVALID':
                # No usable vector for this batch (7.2 review, finding 10): one text at a time, and a text the
                # model answers with no usable vector by itself is skipped for this model, never asked again.
                skipped = _one_by_one(core, index, model, rows, bodies, identity, left, out)
                if skipped is None:
                    break
                continue
            break
        per_text = max(0.001, (time.monotonic() - began) / len(bodies))
        _store_vectors(index, model, rows, vectors)
        out['vectors_added'] += len(rows)
    pending = index.pending_count(model)
    out['vectors_left'] = pending
    if stopped:
        return stopped
    if pending:
        out['again_soon'] = True
        return 'building'
    _retire_other_models(index, model)
    return 'ready'


def _one_by_one(core, index, model, rows, bodies, identity, left, out):
    """After a batch the model gave no usable vector for: each text alone. Returns how many were skipped, or None
    when the time ran out or the model stopped answering (the rest waits for the next step)."""
    skipped = 0
    for row, body in zip(rows, bodies):
        if left() < MIN_STEP_SECONDS or not _model_loaded_now(core):
            return None
        core.deadline = time.monotonic() + max(0.2, left())
        try:
            vector = core._provider_embed([body], identity)
        except Exception as error:  # noqa: BLE001
            if str(getattr(error, 'code', None)) != 'PROVIDER_INVALID':
                return None
            with index.write() as conn:
                conn.execute('INSERT OR IGNORE INTO vector_skips(text_id, model) SELECT ?, ? '
                             'WHERE EXISTS (SELECT 1 FROM texts WHERE text_id=?)', (row['text_id'], model, row['text_id']))
            skipped += 1
            continue
        _store_vectors(index, model, [row], vector)
        out['vectors_added'] += 1
    out['vectors_skipped'] = out.get('vectors_skipped', 0) + skipped
    return skipped


def _retire_other_models(index, model):
    """Once every text has a vector from the project's model, another model's vectors go."""
    if index.conn.execute('SELECT 1 FROM vectors WHERE model<>? UNION ALL SELECT 1 FROM vector_skips WHERE model<>? LIMIT 1',
                          (model, model)).fetchone():
        with index.write() as conn:
            conn.execute('DELETE FROM vectors WHERE model<>?', (model,))
            conn.execute('DELETE FROM vector_skips WHERE model<>?', (model,))
            conn.execute('DELETE FROM signs WHERE model<>?', (model,))
            conn.execute('DELETE FROM models WHERE model<>?', (model,))


def forget(memory, checkpoint_ids, *, timeout=2.0):
    """The 90-day clean-up's part: the pruned checkpoints leave the index. Counts only; never raises.
    When the index is busy the next background step removes them, and search never shows them meanwhile."""
    ids = [cid for cid in dict.fromkeys(checkpoint_ids) if isinstance(cid, str)]
    out = {'state': 'done', 'checkpoints_removed': 0, 'texts_removed': 0}
    if not ids:
        return out
    file = path(memory)
    if not os.path.isfile(file):
        out['state'] = 'no_index'
        return out
    try:
        conn = sqlite3.connect(file, timeout=timeout, isolation_level=None, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sources'").fetchone() is None:
                out['state'] = 'no_index'
                return out
            index = Index(conn, file, True)
            for start in range(0, len(ids), READ_BATCH):
                chunk = ids[start:start + READ_BATCH]
                with index.write() as write:
                    present = [row[0] for row in write.execute('SELECT checkpoint_id FROM sources WHERE checkpoint_id IN ('
                                                               + ','.join('?' for _ in chunk) + ')', chunk)]
                    out['texts_removed'] += index._drop_occurrences(write, present)
                    out['checkpoints_removed'] += len(present)
                    write.execute("UPDATE meta SET value='' WHERE key='source_mark'")
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 - the next background step removes them
        out['state'] = 'pending'
    return out


def blocked(memory, read_interface=None):
    """Why the background chores cannot prepare this project's index (a BLOCKED code), or None when they can
    (memory_v65_background._run skips switched-off chores, switched-off jobs and offline copies). The project's
    own settings only: PROJECT_MEMORY_BACKGROUND belongs to the process that reads it (tests, one app), not to
    the project. Reads two small settings and one file header; never raises."""
    try:
        import memory_v65_background as background
        enabled, _ = background._settings(background._continuity_block(os.fspath(memory)))
        if not enabled:
            return 'chores_off'
        interface = read_interface(Path(memory) / 'config.yaml') if read_interface is not None else {}
        if ((interface or {}).get('jobs') or {}).get('enabled', True) is False:
            return 'jobs_off'
        if background._offline_copy(os.fspath(memory), interface or {}):
            return 'offline_copy'
    except Exception:  # noqa: BLE001 - not known to be blocked
        return None
    return None


def status(memory, identity=None, project_id=None, store_epoch=None):
    """For status and the control panel: how far back checkpoint search reaches and the index's size.
    Read-only, counts and dates only; None when there is no index yet, or (given the store's project and
    epoch) when the index is another one's, which the background chores start again (7.2 review, 11)."""
    try:
        index = Index.open_read(memory)
    except Exception as error:  # noqa: BLE001 - an observation only
        return {'state': 'unreadable', 'error_code': str(getattr(error, 'code', None) or type(error).__name__)[:40],
                'bytes': size_bytes(memory)}
    if index is None:
        return None
    try:
        if ((project_id is not None and index.meta('project_id') != project_id) or
                (store_epoch is not None and index.meta('store_epoch') != store_epoch)):
            return None
        out = index.counts(model_key(identity) if identity is not None else None)
    finally:
        index.close()
    out['bytes'] = size_bytes(memory)
    out['from'] = _date(out.pop('from_ms'))
    out['to'] = _date(out.pop('to_ms'))
    return out


# ---------------------------------------------------------------------------------------------- searching
def _stem(word):
    """The notes tier's rough stem, so "filtering" finds "filters" here too (memory_v62_search._stem)."""
    if len(word) <= 3:
        return word
    if word.endswith(('ies', 'ied')) and len(word) > 4:
        return word[:-3] + 'y'
    for suffix in ('ingly', 'edly', 'ings', 'ing', 'ed', 'ly'):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            base = word[:-len(suffix)]
            if len(base) >= 4 and base[-1] == base[-2] and base[-1] not in 'aeiouls':
                base = base[:-1]
            return base[:-1] if base.endswith('e') and len(base) > 3 else base
    if word.endswith(('sses', 'shes', 'ches', 'xes', 'zes')):
        word = word[:-2]
    elif word.endswith('s') and not word.endswith('ss'):
        word = word[:-1]
    return word[:-1] if word.endswith('e') and len(word) > 3 else word


def _held(index, words, ends, ranking):
    """{text id: the share of `words` it holds} for the texts that hold any of them (memory_v830_ranking.shares); without
    the word index a bounded scan, newest first, that counts the words."""
    if not words:
        return {}
    if index.fts:
        texts = index.conn.execute('SELECT COUNT(*) FROM texts').fetchone()[0]
        return ranking.shares(index.conn, 'bodies', ('rowid',), words, texts, KEYWORD_CANDIDATES)
    scored = []
    stems = [(_stem(word), word) for word in words]
    for row in index.conn.execute('SELECT b.rowid, b.body, t.last_ms FROM bodies b JOIN texts t ON t.text_id=b.rowid '
                                  'ORDER BY t.last_ms DESC'):
        if time.monotonic() > ends:
            break
        lowered = row[1].lower()
        found = {_stem(w) for w in words_in(lowered)}
        score = sum(1 for stem, word in stems if word in lowered or stem in found)
        if score:
            scored.append((-score, -row[2], row[0]))
    scored.sort()
    return {text_id: -score / len(words) for score, _, text_id in scored[:KEYWORD_CANDIDATES]}


def closest(index, query, key, least, ends):
    """[(likeness, text id)] of the texts at least `least` alike in meaning, best first, how many were looked at, and how
    many there are. Few vectors: all of them, newest first until the time is used. 8.1.0: with many, the likeliest by
    their signs (all of them looked at), then those in full; until every vector has its signs, as with few."""
    model = index.model(key)
    if model is None:
        return [], 0, 0
    total = index.conn.execute('SELECT COUNT(*) FROM vectors WHERE model=? AND dimension=?', (model, query.dimension)).fetchone()[0]
    scored, scanned = [], 0
    mine = int.from_bytes(signs(query.bytes), 'big') if total > SIGN_ABOVE else 0
    if mine and SIGN_SHARE <= _ones(mine) / query.dimension <= 1 - SIGN_SHARE and (index.signed(model) or 0) >= total:
        far = heapq.nsmallest(SIGN_CANDIDATES, ((_ones(int.from_bytes(row[1], 'big') ^ mine), row[0]) for row in
                                                index.conn.execute('SELECT text_id, sign FROM signs WHERE model=?', (model,))))
        for start in range(0, len(far), 400):
            if time.monotonic() > ends:
                break
            part = [text_id for _, text_id in far[start:start + 400]]
            for row in index.conn.execute('SELECT text_id, encoding, scale, norm, bsum, vector FROM vectors WHERE model=? AND dimension=? '
                                          'AND text_id IN (' + ','.join('?' for _ in part) + ')', [model, query.dimension, *part]):
                likeness = query.cosine(row[1], row[5], row[2], row[3], row[4])
                if likeness >= least:
                    scored.append((likeness, row[0]))
        scanned = total
    else:
        for row in index.conn.execute('SELECT v.text_id, v.encoding, v.scale, v.norm, v.bsum, v.vector FROM vectors v '
                                      'JOIN texts t ON t.text_id=v.text_id WHERE v.model=? AND v.dimension=? '
                                      'ORDER BY t.last_ms DESC, t.text_id DESC', (model, query.dimension)):
            if scanned % 64 == 0 and time.monotonic() > ends:
                break
            scanned += 1
            likeness = query.cosine(row[1], row[5], row[2], row[3], row[4])
            if likeness >= least:
                scored.append((likeness, row[0]))
    scored.sort(key=lambda pair: (-pair[0], pair[1]))
    return scored, scanned, total


def compared(index, queries, key, ends, also=()):
    """8.3.0: how alike the texts are to each of a question's wordings (`queries`): ([{text id: likeness}] for each of
    them, [their likenesses for the average], how many texts were looked at, how many there are). Few vectors: every
    text, newest first until the time is used. Many: some spread evenly over all of them (for the average), each
    wording's likeliest by their signs, and the texts in `also`; each of those with every wording."""
    likenesses, sample = [{} for _ in queries], [[] for _ in queries]
    model = index.model(key) if queries else None
    if model is None:
        return likenesses, sample, 0, 0
    dimension = queries[0].dimension
    total = index.conn.execute('SELECT COUNT(*) FROM vectors WHERE model=? AND dimension=?', (model, dimension)).fetchone()[0]
    looked = 0

    def look(rows):
        nonlocal looked
        for row in rows:
            if looked % 64 == 0 and time.monotonic() > ends:
                return False
            looked += 1
            for query, found in zip(queries, likenesses):
                found[row[0]] = query.cosine(row[1], row[5], row[2], row[3], row[4])
        return True
    marks = [int.from_bytes(signs(query.bytes), 'big') for query in queries] if total > SIGN_ABOVE else []
    if marks and all(SIGN_SHARE <= _ones(mine) / dimension <= 1 - SIGN_SHARE for mine in marks) and (index.signed(model) or 0) >= total:
        rows = [(int.from_bytes(row[1], 'big'), row[0]) for row in
                index.conn.execute('SELECT text_id, sign FROM signs WHERE model=? ORDER BY text_id', (model,))]
        evenly = [text_id for _, text_id in rows[::max(1, len(rows) // SAMPLE)]]
        near = [text_id for mine in marks for _, text_id in
                heapq.nsmallest(SIGN_CANDIDATES, ((_ones(theirs ^ mine), text_id) for theirs, text_id in rows))]
        wanted, whole = list(dict.fromkeys([*evenly, *near, *also])), True
        for start in range(0, len(wanted), 400):
            part = wanted[start:start + 400]
            whole = whole and look(index.conn.execute(
                'SELECT text_id, encoding, scale, norm, bsum, vector FROM vectors WHERE model=? AND dimension=? '
                'AND text_id IN (' + ','.join('?' for _ in part) + ')', [model, dimension, *part]))
        sample = [[found[text_id] for text_id in evenly if text_id in found] for found in likenesses]
        return likenesses, sample, total if whole else looked, total
    look(index.conn.execute('SELECT v.text_id, v.encoding, v.scale, v.norm, v.bsum, v.vector FROM vectors v '
                            'JOIN texts t ON t.text_id=v.text_id WHERE v.model=? AND v.dimension=? '
                            'ORDER BY t.last_ms DESC, t.text_id DESC', (model, dimension)))
    return likenesses, [list(found.values()) for found in likenesses], looked, total


def _existing(core, checkpoint_ids):
    """Which of these checkpoints the continuity store still holds (one read), and how many it holds."""
    ids = list(dict.fromkeys(checkpoint_ids))
    found = set()
    with core.connection(plane='continuity', maintenance=True) as conn:
        core._assert_continuity(conn)
        total = conn.execute('SELECT COUNT(*) FROM checkpoints').fetchone()[0]
        for start in range(0, len(ids), 400):
            chunk = ids[start:start + 400]
            found.update(row[0] for row in conn.execute('SELECT checkpoint_id FROM checkpoints WHERE checkpoint_id IN ('
                                                        + ','.join('?' for _ in chunk) + ')', chunk))
    return found, total


def _ranked(index, wordings, key, least, ends, ranking):
    """([text id], best first, {text id: how it matched}, vectors looked at, vectors there are) of a question's wordings,
    each (its words, its vector or None). A text comes in when it holds one of the words, or is at least `least` alike."""
    held = [_held(index, words, ends, ranking) for words, _ in wordings]
    queries = [Query(vector) for _, vector in wordings if key and vector is not None]
    likenesses, sample, looked, total = compared(index, queries, key, ends, dict.fromkeys(i for found in held for i in found))
    matched = {text_id: {'words'} for found in held for text_id in found}
    for found in likenesses:
        for text_id, likeness in found.items():
            if likeness >= least:
                matched.setdefault(text_id, set()).add('meaning')
    by_meaning = iter(zip(likenesses, sample))
    parts = []
    for (_, vector), found in zip(wordings, held):
        theirs, values = next(by_meaning) if key and vector is not None else (None, ())
        parts.append((theirs or None, ranking.usual(values), found))
    return [text_id for text_id, _ in ranking.ordered(parts) if text_id in matched], matched, looked, total


def search(control, query, limit, *, exclude=(), seconds=SEARCH_SECONDS, per_checkpoint=PER_CHECKPOINT, others=()):
    """The history tier of one search: checkpoint texts that match `query` by words and (when the
    question was embedded by the project's own model) by meaning, ranked by both together (memory_v830_ranking),
    each with the date, task and checkpoint it came from. None when switched off or nothing was asked; a tier with no items
    and a note while the index is not ready. Reads only. per_checkpoint None: no limit per checkpoint
    (search_memory applies it after leaving out the notes its reply shows). 8.3.0: `others` are the question's other
    wordings, each as (text, its vector or None): one list for all of them."""
    c = control.c
    if limit <= 0 or not str(query).strip():
        return None
    tier = {'authority': 'history', 'about': ABOUT, 'items': []}
    spare = c.deadline - time.monotonic()
    if spare < 0.3:
        tier.update(state='skipped_for_time')
        return tier
    ends = time.monotonic() + min(seconds, spare * 0.5)

    def not_ready():
        reason = blocked(c.directory, getattr(control.v, 'read_interface', None))
        if reason:
            tier.update(state='blocked', blocked=reason, note=BLOCKED[reason])
        else:
            tier.update(state='not_ready', note=NOT_READY)
        return tier
    try:
        index = Index.open_read(c.directory)
    except Unavailable as error:
        if error.code == 'NOT_READY':
            return not_ready()
        tier.update(state='unavailable', error_code=error.code)
        return tier
    except Exception as error:  # noqa: BLE001 - search goes on without history
        tier.update(state='unavailable', error_code=str(getattr(error, 'code', None) or type(error).__name__)[:40])
        return tier
    if index is None:
        return not_ready()
    try:
        # One read transaction: every read below sees the same index, also while the background chores or the
        # clean-up change it (7.2 review, finding 6).
        index.conn.execute('BEGIN')
        if (index.meta('project_id') != control.r.get('project_id') or
                index.meta('store_epoch') != control.r.get('store_epoch')):
            return not_ready()
        vector = getattr(control, 'query_vector', None)
        semantic, key = getattr(control, 'query_semantic', 'not_requested'), None
        config = getattr(c, 'embedding_config', None) or {}
        if vector is not None and (c.provider is not None or local_endpoint(config.get('endpoint'))):
            key = model_key(control.query_provider)
        elif vector is not None:
            semantic = 'not_local'
        least = config.get('vector_min_cos', 0.45)
        ordered, matches, scanned, with_vectors = _ranked(
            index, [(terms(text), its_vector) for text, its_vector in ((query, vector), *others)], key, least, ends,
            control.v.load_module('pm830_ranking', 'memory_v830_ranking.py'))
        if key:
            semantic = 'available' if scanned >= with_vectors else 'partial'
        ordered = ordered[:max(limit * 4, 12)]
        meaning = any('meaning' in matched for matched in matches.values())
        details = {}
        for text_id in ordered:
            details[text_id] = index.conn.execute(
                'SELECT s.checkpoint_id, o.field, o.created_ms, s.task_id, s.app FROM occurrences o JOIN sources s '
                'ON s.source_id=o.source_id WHERE o.text_id=? ORDER BY o.created_ms DESC, s.checkpoint_id DESC LIMIT ?',
                (text_id, OCCURRENCES_CHECKED)).fetchall()
        alive, total = _existing(c, [row[0] for rows in details.values() for row in rows])
        excluded = {' '.join(str(text).casefold().split()) for text in exclude if isinstance(text, str)}
        taken = {}
        for text_id in ordered:
            matched = matches[text_id]
            if len(tier['items']) >= limit:
                break
            rows = [row for row in details[text_id] if row[0] in alive]
            if not rows:
                continue                    # pruned by the clean-up meanwhile: never shown
            body = index.body(text_id) or ''
            if ' '.join(body[:600].casefold().split()) in excluded:
                continue                    # already among this search's unsorted notes
            newest = rows[0]
            if per_checkpoint is not None and taken.get(newest[0], 0) >= per_checkpoint:
                continue
            text = index.conn.execute('SELECT chars, first_ms FROM texts WHERE text_id=?', (text_id,)).fetchone()
            if text is None:
                continue
            taken[newest[0]] = taken.get(newest[0], 0) + 1
            held = index.conn.execute('SELECT COUNT(DISTINCT source_id) FROM occurrences WHERE text_id=?', (text_id,)).fetchone()[0]
            field = FIELDS[newest[1]][0] if type(newest[1]) is int and 0 <= newest[1] < len(FIELDS) else None
            item = {'text': body[:SNIPPET_CHARS], 'truncated': text[0] > SNIPPET_CHARS, 'kind': LABELS.get(field, 'note'),
                    'saved': _date(newest[2]), 'checkpoints': held, 'task_id': newest[3], 'app': newest[4],
                    'checkpoint_id': newest[0], 'matched': ' and '.join(sorted(matched, key=['words', 'meaning'].index))}
            first = _date(text[1])
            if first and first != item['saved']:
                item['first_saved'] = first
            tier['items'].append(item)
        counts = index.counts(model_key(control.query_provider) if getattr(control, 'query_provider', None) else None)
        tier['reach'] = {'checkpoints': counts['checkpoints_indexed'], 'of': total, 'from': _date(counts['from_ms']),
                         'texts': counts['texts'], 'by_meaning': counts.get('texts_with_meaning')}
        tier['matching'] = 'words and meaning' if meaning else 'words'
        tier['semantic_status'] = semantic
        tier['state'] = 'ready' if counts['complete'] and counts['checkpoints_indexed'] + counts['checkpoints_unverified'] + \
            counts['checkpoints_other_project'] >= total else 'building'
        if tier['state'] == 'building':
            reason = blocked(c.directory, getattr(control.v, 'read_interface', None))
            tier['note'] = BLOCKED[reason] if reason else NOT_READY
            if reason:
                tier['blocked'] = reason
        return tier
    except Exception as error:  # noqa: BLE001 - search goes on without history
        if getattr(error, 'code', None) == 'STORAGE_BUSY':
            raise
        return {'authority': 'history', 'about': ABOUT, 'items': [], 'state': 'unavailable',
                'error_code': str(getattr(error, 'code', None) or type(error).__name__)[:40]}
    finally:
        index.close()
