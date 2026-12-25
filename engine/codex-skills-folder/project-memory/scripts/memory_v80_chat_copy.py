# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.0.0: a project's own copy of what was said in its chats.

What the AI did not think to write down used to be lost: the exact wording of an instruction, an option that was
turned down and why, whether something was ever discussed. With the person's yes, the project keeps the person's
messages and the AI's final replies, as the chat happens, from the hooks (no log file is read).

Kept: only those two kinds of text. Never tool output, file contents, images, the chat app's own notices, or what a
helper agent said or was told. Before anything is written, values that look like secrets are blanked (the screen
checkpoints use) and a text longer than MAX_CHARS keeps its start and a note of its full length. The raw text is
never written anywhere else.

Where: one file per project, runtime/chat-copy.sqlite (mode 0600, text compressed, its own word index), apart from
the memory store, so saves, the daily backup copy and updates never touch it. A .gitignore beside it names it, so a
project kept in git never picks it up.

Who reads it: this project's own searches only, as history ("said in a chat on <date>"), never as a rule. Nothing
here reads or writes another project's file.

Limits: a size cap per project (the oldest wording goes first; saved memories are never touched by this). Forgetting
one exchange, one chat or everything removes the text and its index entries and overwrites what they left behind.
Off until the person has been asked (chat_copy_enabled); switched off again, nothing new is kept and nothing is read.
"""
from __future__ import annotations

import contextlib
import hashlib
import os
import re
import sqlite3
import time
import unicodedata
import zlib
from urllib.parse import quote

NAME = 'chat-copy.sqlite'
FORMAT = 1
MAX_CHARS = 8000                 # a longer message, paste or reply keeps its start and a note of its length
CAP_MB_DEFAULT = 500
WARN_SHARE = 0.8                 # the page warns at four fifths of the cap
BUSY_SECONDS = 0.2               # a hook waits this long for another hook's write, then lets this text go
TRIM_BATCH = 200                 # exchanges removed at a time when the cap is reached
SNIPPET_CHARS = 300
WHO = ('person', 'ai')
GITIGNORE_LINES = (NAME, NAME + '-wal', NAME + '-shm', NAME + '-journal')
SCHEMA = (
    'CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)',
    'CREATE TABLE IF NOT EXISTS chats(chat INTEGER PRIMARY KEY, chat_key TEXT NOT NULL UNIQUE, app TEXT NOT NULL, '
    'first_ms INTEGER NOT NULL, last_ms INTEGER NOT NULL)',
    'CREATE TABLE IF NOT EXISTS exchanges(exchange INTEGER PRIMARY KEY, chat INTEGER NOT NULL REFERENCES chats(chat), '
    'at_ms INTEGER NOT NULL, who TEXT NOT NULL, chars INTEGER NOT NULL, kept_chars INTEGER NOT NULL, '
    'blanked INTEGER NOT NULL, sha256 TEXT NOT NULL, body BLOB NOT NULL)',
    'CREATE INDEX IF NOT EXISTS exchanges_by_time ON exchanges(at_ms, exchange)',
    'CREATE INDEX IF NOT EXISTS exchanges_by_chat ON exchanges(chat, exchange)',
    "CREATE VIRTUAL TABLE IF NOT EXISTS words USING fts5(body, content='', tokenize='porter unicode61')",
    # 8.1.0: what the person forgot one by one, so that bringing in earlier chats does not bring it back. No words: for a
    # message its side, its time and four digits (_mark); for a whole chat '*', the chat and the moment it was forgotten.
    'CREATE TABLE IF NOT EXISTS forgotten(who TEXT NOT NULL, mark TEXT NOT NULL, at_ms INTEGER NOT NULL, '
    'PRIMARY KEY(who, mark, at_ms)) WITHOUT ROWID',
)


# 8.1.0: the blocks a chat app puts in front of a person's message, or behind it, as its own text (reminders, notices, what
# is open in the editor or the browser). They are not what the person said.
APP_BLOCKS = ('system-reminder', 'task-notification', 'ci-monitor-event', 'side-sessions-event', 'local-command-caveat',
              'local-command-stdout', 'local-command-stderr', 'ide_selection', 'ide_opened_file', 'ide_diagnostics',
              'artifact-view-context', 'in-app-browser-context', 'heartbeat')
# 8.3.0: what another AI wrote to the chat: a helper agent's report, or a message from another chat. It comes alone or in front
# of other text, sometimes with a line of the app before it and a paragraph after it. One kept before 8.3.0 was cut at the
# kept length, so its end is missing: then all of it is the other AI's.
FROM_AN_AI = re.compile(r'(?:Another Claude session sent a message(?: while you were working)?:\s*)?'
                        r'<(agent-message|cross-session-message) from="[^"<>\n]{1,200}"[^<>\n]{0,400}>')
AFTER_AN_AI = re.compile(r'\s*(?:That ["\u201c]other Claude session["\u201d] is an agent|This came from another Claude session)[^\n]*')
# A command typed with a slash, as Claude Code writes it down; and the list of files Codex puts before the person's words.
SLASH = re.compile(r'<command-name>\s*/?([^<]*?)\s*</command-name>\s*(?:<command-message>[^<]*</command-message>\s*)?'
                   r'(?:<command-args>(.*?)</command-args>)?\s*$', re.DOTALL)
FILES_FIRST = re.compile(r'(?:# (?:Files (?:mentioned|pasted) by the user|In app browser):.*?\n)?## My request(?: for Codex)?:[ \t]*\n', re.DOTALL)


def persons_words(text):
    """8.1.0: a message without the app's own blocks at its front and its end; '' when nothing else is in it. A block in
    the middle stays: the person may have written about one."""
    text = str(text or '')
    cut = True
    while cut:
        cut = False
        text = text.strip()
        other = FROM_AN_AI.match(text)
        if other:
            end = text.find('</' + other[1] + '>', other.end())
            if end >= 0:
                text, cut = text[end + len(other[1]) + 3:], True
                after = AFTER_AN_AI.match(text)
                text = text[after.end():] if after else text
                continue
            if len(text) > MAX_CHARS // 2:
                return ''
        for tag in APP_BLOCKS:
            opens = re.match('<' + tag + r'(?:\s[^<>]{0,400})?>', text)
            end = text.find('</' + tag + '>') if opens else -1
            if end >= 0:
                text, cut = text[end + len(tag) + 3:], True
                break
            if text.endswith('</' + tag + '>'):
                start = max(text.rfind('<' + tag + '>'), text.rfind('<' + tag + ' '))
                if start >= 0:
                    text, cut = text[:start], True
                    break
    typed = SLASH.match(text)
    if typed:                         # "/loop check the build" is what the person typed; "/model" alone says nothing
        words = (typed.group(2) or '').strip()
        return '/' + typed.group(1) + ' ' + words if words else ''
    files = FILES_FIRST.match(text)
    return text[files.end():].strip() if files else text


ACCENTED = re.compile('[\u00c0-\u024f\u1e00-\u1eff]')


def _low(text):
    """8.1.0: a text in small letters to look a word up in, a letter with one accent as the plain letter, as the word index
    has it (memory_v72_checkpoint_index.words_in). Every letter keeps its place."""
    def plain(found):
        parts = unicodedata.normalize('NFD', found[0])
        return parts[0] if len(parts) == 2 and parts[0].isascii() else found[0]
    return text.lower() if text.isascii() else ACCENTED.sub(plain, text.lower())


class Unavailable(Exception):
    """The copy cannot be used now (a code, never text from it)."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def path(memory):
    return os.path.join(os.fspath(memory), 'runtime', NAME)


def _app(chat_key):
    prefix = str(chat_key or '').split(':', 1)[0]
    return prefix if re.fullmatch(r'[a-z0-9-]{1,24}', prefix) else 'other'


def _date(ms):
    return time.strftime('%-d %b %Y' if os.name != 'nt' else '%d %b %Y', time.gmtime(ms / 1000)).lstrip('0')


def _pack(text):
    return zlib.compress(text.encode('utf-8'), 6)


def _unpack(blob):
    return zlib.decompress(bytes(blob)).decode('utf-8')


def _connect(file, *, write, timeout=BUSY_SECONDS):
    if write:
        conn = sqlite3.connect(file, timeout=timeout, isolation_level=None)
    else:
        conn = sqlite3.connect('file:' + quote(os.path.abspath(file), safe='/') + '?mode=ro', uri=True, timeout=timeout,
                               isolation_level=None)
    conn.row_factory = sqlite3.Row
    return conn


def _ignore_file(folder):
    """A .gitignore beside the copy that names it (lines added to one that is already there, nothing removed)."""
    file = os.path.join(folder, '.gitignore')
    try:
        try:
            with open(file, encoding='utf-8') as stream:
                have = stream.read()
        except FileNotFoundError:
            have = ''
        missing = [line for line in GITIGNORE_LINES if line not in have.splitlines()]
        if missing:
            with open(file, 'a', encoding='utf-8') as stream:
                stream.write(('' if not have or have.endswith('\n') else '\n') + '\n'.join(missing) + '\n')
    except OSError:
        pass                         # the copy is still private by its mode; the ignore file is one more guard


def _open_write(memory, project_id):
    """The copy, created when it is not there. Refuses a link, and a copy that belongs to another project."""
    file = path(memory)
    folder = os.path.dirname(file)
    if os.path.islink(file) or os.path.islink(folder):
        raise Unavailable('LINKED')
    os.makedirs(folder, mode=0o700, exist_ok=True)
    fresh = not os.path.exists(file)
    if fresh:
        os.close(os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0), 0o600))
        _ignore_file(folder)
    conn = _connect(file, write=True)
    try:
        conn.execute('PRAGMA secure_delete=ON')
        if fresh:
            conn.execute('PRAGMA auto_vacuum=INCREMENTAL')
            conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('BEGIN IMMEDIATE')
        for statement in SCHEMA:
            conn.execute(statement)
        owner = conn.execute("SELECT value FROM meta WHERE key='project_id'").fetchone()
        if owner is None:
            conn.execute("INSERT INTO meta(key, value) VALUES ('format', ?), ('project_id', ?), ('created_ms', ?)",
                         (str(FORMAT), str(project_id), str(int(time.time() * 1000))))
        elif owner[0] != str(project_id):
            raise Unavailable('OTHER_PROJECT')
        if conn.execute("SELECT value FROM meta WHERE key='format'").fetchone()[0] != str(FORMAT):
            raise Unavailable('OTHER_FORMAT')
        return conn
    except BaseException:
        with contextlib.suppress(sqlite3.Error):
            conn.execute('ROLLBACK')
        conn.close()
        raise


def _open_read(memory, project_id):
    file = path(memory)
    if not os.path.isfile(file) or os.path.islink(file):
        return None
    conn = _connect(file, write=False)
    try:
        conn.execute('PRAGMA query_only=1')
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='meta'").fetchone() is None:
            raise Unavailable('NOT_READY')
        meta = {row[0]: row[1] for row in conn.execute('SELECT key, value FROM meta')}
        if meta.get('format') != str(FORMAT):
            raise Unavailable('OTHER_FORMAT')
        if project_id is not None and meta.get('project_id') != str(project_id):
            raise Unavailable('OTHER_PROJECT')     # a copy of another project is never read
        return conn
    except BaseException:
        conn.close()
        raise


def _used_bytes(conn):
    size, pages, free = (conn.execute('PRAGMA ' + name).fetchone()[0] for name in ('page_size', 'page_count', 'freelist_count'))
    return size * (pages - free)


def prepare(text, redact):
    """(text to keep, full length in characters, values blanked) for one message or reply: cut to its start
    first, then screened for secrets. Nothing of the rest is kept anywhere."""
    text = str(text)
    full = len(text)
    kept = text[:MAX_CHARS]
    screened = redact(kept)
    return screened, full, screened.count('[REDACTED]') - kept.count('[REDACTED]')


def add(memory, *, project_id, chat_key, who, text, redact, at_ms=None, cap_mb=CAP_MB_DEFAULT):
    """Keep one message of the person or one final reply of the AI. Returns a small outcome (state, sizes), never
    the text. The same text twice in a row from the same side of one chat is kept once (a stop hook can fire again
    for the same reply)."""
    if who not in WHO or not isinstance(text, str) or not text.strip() or not isinstance(chat_key, str) or not chat_key:
        return {'state': 'nothing'}
    kept, full, blanked = prepare(text, redact)
    digest = hashlib.sha256(kept.encode('utf-8')).hexdigest()
    now = int(time.time() * 1000) if at_ms is None else int(at_ms)
    conn = _open_write(memory, project_id)
    try:
        row = conn.execute('SELECT chat FROM chats WHERE chat_key=?', (chat_key,)).fetchone()
        if row is None:
            chat = conn.execute('INSERT INTO chats(chat_key, app, first_ms, last_ms) VALUES (?,?,?,?)',
                                (chat_key, _app(chat_key), now, now)).lastrowid
        else:
            chat = row[0]
            last = conn.execute('SELECT who, sha256 FROM exchanges WHERE chat=? ORDER BY exchange DESC LIMIT 1', (chat,)).fetchone()
            if last is not None and (last[0], last[1]) == (who, digest):
                conn.execute('COMMIT')
                return {'state': 'already_kept'}
            conn.execute('UPDATE chats SET last_ms=? WHERE chat=?', (now, chat))
        exchange = conn.execute('INSERT INTO exchanges(chat, at_ms, who, chars, kept_chars, blanked, sha256, body) '
                                'VALUES (?,?,?,?,?,?,?,?)', (chat, now, who, full, len(kept), blanked, digest, _pack(kept))).lastrowid
        conn.execute('INSERT INTO words(rowid, body) VALUES (?,?)', (exchange, kept))
        trimmed = _trim(conn, cap_mb)
        conn.execute('COMMIT')
        if trimmed:
            with contextlib.suppress(sqlite3.Error):
                conn.execute('PRAGMA incremental_vacuum')
        return {'state': 'kept', 'chars': full, 'kept_chars': len(kept), 'blanked': blanked, 'trimmed': trimmed}
    except BaseException:
        with contextlib.suppress(sqlite3.Error):
            conn.execute('ROLLBACK')
        raise
    finally:
        conn.close()


def chats_that_saved_here(memory):
    """8.1.0: the chats this memory knows as its own (they opened a task or saved a checkpoint here), as the copy names
    them. An earlier chat of a project whose folder was moved or renamed since is still this project's. Read-only; an empty
    set when a store cannot be read now."""
    out = set()
    for file, sql in (('memory.sqlite', 'SELECT DISTINCT host_session_key FROM pm_task_runs'),
                      (os.path.join('runtime', 'continuity.sqlite'), 'SELECT DISTINCT host_session_key FROM checkpoints')):
        with contextlib.suppress(sqlite3.Error, OSError):
            with contextlib.closing(sqlite3.connect('file:' + quote(os.path.abspath(os.path.join(os.fspath(memory), file)), safe='/') + '?mode=ro',
                                                    uri=True, timeout=2.0)) as conn:
                out.update(row[0] for row in conn.execute(sql) if isinstance(row[0], str) and ':' in row[0])
    return out


def _mark(who, text):
    """8.1.0: what stays of a forgotten message: four digits of the fingerprint of how it began. They tell nothing about its
    words; together with its side and its time they are enough to know it again in the app's own log."""
    said = persons_words(text) if who == 'person' else text
    return hashlib.sha256(' '.join(said[:200].split()).encode('utf-8')).hexdigest()[:4]


def bring_in(memory, *, project_id, chat_key, items, redact, cap_mb=CAP_MB_DEFAULT):
    """8.1.0: earlier messages of one chat, read by Setup's side from the app's own log because the person asked for it:
    [(at_ms, who, text)] in the order they were said. What the copy already holds of that chat is not kept twice (the same
    side saying the same text within a minute of that time, or at that very moment in another chat, which a copied chat
    has), nothing goes past the size cap (older wording would only push itself out again), and a chat or a message the
    person forgot stays forgotten. {'kept': n, 'already': n, 'left': n}, and 'forgotten': n when some was left out for it."""
    out = {'kept': 0, 'already': 0, 'left': 0}
    rows = []
    for at_ms, who, text in items:
        text = persons_words(text) if who == 'person' else text
        if who in WHO and isinstance(text, str) and text.strip():
            rows.append((int(at_ms), who, *prepare(text, redact)))
    if not rows or not isinstance(chat_key, str) or not chat_key:
        return out
    cap = max(1, int(cap_mb)) * 1024 * 1024
    conn = _open_write(memory, project_id)
    try:
        head = conn.execute('SELECT chat, first_ms, last_ms FROM chats WHERE chat_key=?', (chat_key,)).fetchone()
        have = {}
        if head is not None:
            for row in conn.execute('SELECT who, sha256, at_ms, body FROM exchanges WHERE chat=?', (head['chat'],)):
                have.setdefault((row['who'], row['sha256']), []).append(row['at_ms'])
                if row['who'] == 'person':        # kept before 8.1.0 with the app's own text still around the words
                    said = hashlib.sha256(_said(row).encode('utf-8')).hexdigest()
                    if said != row['sha256']:
                        have.setdefault(('person', said), []).append(row['at_ms'])
        chat = head['chat'] if head is not None else None
        gone_until = conn.execute("SELECT MAX(at_ms) FROM forgotten WHERE who='*' AND mark=?", (chat_key,)).fetchone()[0] or 0
        for at_ms, who, kept, full, blanked in rows:
            digest = hashlib.sha256(kept.encode('utf-8')).hexdigest()
            if at_ms <= gone_until or conn.execute('SELECT 1 FROM forgotten WHERE who=? AND mark=? AND at_ms BETWEEN ? AND ?',
                                                   (who, _mark(who, kept), at_ms - 60000, at_ms + 60000)).fetchone():
                out['forgotten'] = out.get('forgotten', 0) + 1
                continue
            if any(abs(at_ms - seen) <= 60000 for seen in have.get((who, digest), ())) or conn.execute(
                    'SELECT 1 FROM exchanges WHERE at_ms=? AND sha256=? AND who=?', (at_ms, digest, who)).fetchone():
                out['already'] += 1
                continue
            if _used_bytes(conn) + len(kept.encode('utf-8')) > cap:
                out['left'] += 1
                continue
            if chat is None:
                chat = conn.execute('INSERT INTO chats(chat_key, app, first_ms, last_ms) VALUES (?,?,?,?)', (chat_key, _app(chat_key), at_ms, at_ms)).lastrowid
            exchange = conn.execute('INSERT INTO exchanges(chat, at_ms, who, chars, kept_chars, blanked, sha256, body) VALUES (?,?,?,?,?,?,?,?)',
                                    (chat, at_ms, who, full, len(kept), blanked, digest, _pack(kept))).lastrowid
            conn.execute('INSERT INTO words(rowid, body) VALUES (?,?)', (exchange, kept))
            have.setdefault((who, digest), []).append(at_ms)
            out['kept'] += 1
        if chat is not None:
            conn.execute('UPDATE chats SET first_ms=(SELECT MIN(at_ms) FROM exchanges WHERE chat=?), last_ms=(SELECT MAX(at_ms) FROM exchanges WHERE chat=?) '
                         'WHERE chat=? AND EXISTS (SELECT 1 FROM exchanges WHERE chat=?)', (chat, chat, chat, chat))
        conn.execute('COMMIT')
        return out
    except BaseException:
        with contextlib.suppress(sqlite3.Error):
            conn.execute('ROLLBACK')
        raise
    finally:
        conn.close()


def _remove(conn, rows):
    """Remove exchanges and their index entries (the index needs each text once more to take its words out)."""
    for row in rows:
        conn.execute("INSERT INTO words(words, rowid, body) VALUES ('delete', ?, ?)", (row['exchange'], _unpack(row['body'])))
        conn.execute('DELETE FROM exchanges WHERE exchange=?', (row['exchange'],))
    conn.execute('DELETE FROM chats WHERE NOT EXISTS (SELECT 1 FROM exchanges e WHERE e.chat=chats.chat)')
    return len(rows)


def _trim(conn, cap_mb):
    """At the cap the oldest wording goes first. Returns how many exchanges went."""
    cap = max(1, int(cap_mb)) * 1024 * 1024
    gone = 0
    while _used_bytes(conn) > cap:
        rows = conn.execute('SELECT exchange, body FROM exchanges ORDER BY at_ms, exchange LIMIT ?', (TRIM_BATCH,)).fetchall()
        if not rows:
            break
        gone += _remove(conn, rows)
    return gone


def search(memory, words, limit, *, project_id, ends=None, asked_by=None):
    """Exchanges that hold the words, best first: dicts with the date, who said it, the app, a snippet, the
    exchange's number and its full length. Reads only; [] when there is no copy.

    8.0.5: `asked_by` is the chat that asks (the app, a colon, the chat). Its newest message of the person is left
    out: that is the message the search is made for, kept a moment before, and not a memory of itself. Everything
    else that chat said is a result like any other."""
    words = [_low(word) for word in words if re.fullmatch(r'\w+', word)]
    if not words or limit <= 0:
        return []
    conn = _open_read(memory, project_id)
    if conn is None:
        return []
    try:
        conn.execute('BEGIN')
        found, seen = [], set()
        if isinstance(asked_by, str) and asked_by:
            newest = conn.execute("SELECT e.exchange FROM exchanges e JOIN chats c ON c.chat=e.chat WHERE c.chat_key=? AND "
                                  "e.who='person' ORDER BY e.at_ms DESC, e.exchange DESC LIMIT 1", (asked_by,)).fetchone()
            if newest is not None:
                seen.add(newest[0])
        for joiner in ((' AND ', ' OR ') if len(words) > 1 else (' AND ',)):
            expression = joiner.join('"' + word + '"' for word in words)
            for row in conn.execute('SELECT rowid FROM words WHERE words MATCH ? ORDER BY rank LIMIT ?', (expression, limit * 3 + 1)):
                if row[0] not in seen:
                    seen.add(row[0])
                    found.append(row[0])
            if len(found) >= limit or (ends is not None and time.monotonic() > ends):
                break
        out = []
        for exchange in found[:limit * 3]:
            row = conn.execute('SELECT e.exchange, e.at_ms, e.who, e.chars, e.kept_chars, e.body, c.app, c.chat_key FROM exchanges e '
                               'JOIN chats c ON c.chat=e.chat WHERE e.exchange=?', (exchange,)).fetchone()
            if row is None:
                continue
            if not _holds(row, words, False):
                continue
            text = _said(row)
            out.append({'exchange': row['exchange'], 'said': _date(row['at_ms']), 'at_ms': row['at_ms'], 'who': row['who'],
                        'app': row['app'], 'text': text[:SNIPPET_CHARS], 'truncated': len(text) > SNIPPET_CHARS,
                        'chars': row['chars'], 'cut_at': row['kept_chars'] if row['chars'] > row['kept_chars'] else None})
            if len(out) >= limit:
                break
        return out
    finally:
        conn.close()


def read(memory, exchange, *, project_id, around=2):
    """One exchange in full with the ones just before and after it in the same chat (the "whole exchange" a
    search result points at). None when it is not there."""
    conn = _open_read(memory, project_id)
    if conn is None:
        return None
    try:
        row = conn.execute('SELECT chat, at_ms FROM exchanges WHERE exchange=?', (int(exchange),)).fetchone()
        if row is None:
            return None
        # in the order it was said (8.1.0: a chat brought in later has higher numbers than its days)
        rows = conn.execute('SELECT * FROM (SELECT exchange, at_ms, who, chars, kept_chars, body FROM exchanges WHERE chat=? AND '
                            '(at_ms, exchange)<=(?, ?) ORDER BY at_ms DESC, exchange DESC LIMIT ?) UNION SELECT * FROM (SELECT exchange, at_ms, '
                            'who, chars, kept_chars, body FROM exchanges WHERE chat=? AND (at_ms, exchange)>(?, ?) ORDER BY at_ms, exchange '
                            'LIMIT ?) ORDER BY at_ms, exchange',
                            (row[0], row[1], int(exchange), around + 1, row[0], row[1], int(exchange), around)).fetchall()
        return [{'exchange': r['exchange'], 'said': _date(r['at_ms']), 'who': r['who'] if _said(r) else 'app', 'text': _said(r) or _unpack(r['body']),
                 'chars': r['chars'], 'cut_at': r['kept_chars'] if r['chars'] > r['kept_chars'] else None} for r in rows]
    finally:
        conn.close()


def chats(memory, *, project_id, limit=200):
    """The chats the copy holds, newest first, for the project's page: the app, the dates and how many exchanges
    each has, and the key to forget one by. No text."""
    conn = _open_read(memory, project_id)
    if conn is None:
        return []
    try:
        rows = conn.execute('SELECT c.chat_key, c.app, c.first_ms, c.last_ms, COUNT(e.exchange) AS exchanges FROM chats c '
                            'LEFT JOIN exchanges e ON e.chat=c.chat GROUP BY c.chat ORDER BY c.last_ms DESC, c.chat DESC LIMIT ?',
                            (max(1, min(int(limit), 1000)),)).fetchall()
        return [{'chat_key': row['chat_key'], 'app': row['app'], 'from': _date(row['first_ms']), 'to': _date(row['last_ms']),
                 'from_ms': row['first_ms'], 'to_ms': row['last_ms'], 'exchanges': row['exchanges']} for row in rows]
    finally:
        conn.close()


def _line(text, words=(), n=170):
    """One line of a text for a list: its beginning, or the stretch around the first of `words` it holds."""
    text = ' '.join(text.split())
    low, at = _low(text), -1
    for word in words:
        found = low.find(word)
        if found >= 0 and (at < 0 or found < at):
            at = found
    start = 0 if at < n // 2 else at - n // 3
    if start:
        start = text.find(' ', start) + 1 or start
    out = text[start:start + n]
    return ('… ' if start else '') + (out.rsplit(' ', 1)[0] + ' …' if start + n < len(text) and ' ' in out else out)


def _said(row):
    """The text of a kept exchange: of the person's messages only their own words (persons_words), '' for a notice."""
    text = _unpack(row['body'])
    return text if row['who'] == 'ai' else persons_words(text)


def _holds(row, words, every):
    """8.1.0: whether the words were found in what was said, and not only in the app's own text beside it."""
    raw = _unpack(row['body'])
    if row['who'] == 'ai' or len(persons_words(raw)) == len(raw.strip()):
        return True
    said = _low(persons_words(raw))
    return bool(said) and (all if every else any)(word[:max(3, len(word) - 4)] in said for word in words)


def shelf(memory, *, project_id, words=(), limit=300):
    """8.1, for the person's own page of kept chats (only the control panel calls it): the chats, newest first, each with
    the words it began with and one line of it; with `words`, only the chats where all of them are said in one message,
    with the line that says them. {'chats': [...], 'total': n}."""
    words = [_low(word) for word in words if re.fullmatch(r'\w+', word)][:12]
    conn = _open_read(memory, project_id)
    if conn is None:
        return {'chats': [], 'total': 0}
    try:
        conn.execute('BEGIN')
        said = {}
        if words:
            expression = ' AND '.join('"' + word + '"' for word in words)
            for row in conn.execute('SELECT e.exchange, e.chat, e.who, e.body FROM words w JOIN exchanges e ON e.exchange=w.rowid '
                                    'WHERE words MATCH ? ORDER BY rank LIMIT 2000', (expression,)):
                if not _holds(row, words, True):
                    continue
                hit = said.setdefault(row['chat'], {'exchange': row['exchange'], 'who': row['who'], 'body': row['body'], 'times': 0})
                hit['times'] += 1
        rows = conn.execute('SELECT c.chat, c.chat_key, c.app, c.first_ms, c.last_ms, COUNT(e.exchange) AS exchanges FROM chats c '
                            'JOIN exchanges e ON e.chat=c.chat GROUP BY c.chat ORDER BY c.last_ms DESC, c.chat DESC').fetchall()
        rows = [row for row in rows if not words or row['chat'] in said]
        out = []
        for row in rows[:max(1, min(int(limit), 1000))]:
            title, first = '', None
            for kept in conn.execute("SELECT who, body FROM exchanges WHERE chat=? AND who='person' ORDER BY at_ms, exchange LIMIT 6", (row['chat'],)):
                text = _said(kept)
                first = first or _unpack(kept['body'])
                if text:
                    title = _line(text, n=90)
                    break
            hit = said.get(row['chat'])
            reply = None if hit else conn.execute("SELECT body FROM exchanges WHERE chat=? AND who='ai' ORDER BY at_ms, exchange LIMIT 1", (row['chat'],)).fetchone()
            out.append({'chat_key': row['chat_key'], 'app': row['app'], 'from_ms': row['first_ms'], 'to_ms': row['last_ms'],
                        'exchanges': row['exchanges'], 'title': title or _line(first or '', n=90),
                        'line': _line(_said(hit), words) if hit else _line(_unpack(reply[0])) if reply else '',
                        'exchange': hit['exchange'] if hit else None, 'times': hit['times'] if hit else 0})
        return {'chats': out, 'total': len(rows)}
    finally:
        conn.close()


def transcript(memory, *, project_id, chat_key, before=None, limit=400):
    """8.1, for the person's own page: what was said in one kept chat, in order, the last `limit` messages (older ones with
    `before`, the number of the oldest message shown). None when the copy does not hold that chat."""
    conn = _open_read(memory, project_id)
    if conn is None:
        return None
    try:
        conn.execute('BEGIN')
        head = conn.execute('SELECT chat, chat_key, app, first_ms, last_ms FROM chats WHERE chat_key=?', (chat_key,)).fetchone()
        if head is None:
            return None
        limit, shown = max(1, min(int(limit), 1000)), None
        if before:
            shown = conn.execute('SELECT at_ms, exchange FROM exchanges WHERE chat=? AND exchange=?', (head['chat'], int(before))).fetchone()
        rows = conn.execute('SELECT exchange, at_ms, who, chars, kept_chars, body FROM exchanges WHERE chat=? AND (at_ms, exchange)<(?, ?) '
                            'ORDER BY at_ms DESC, exchange DESC LIMIT ?', (head['chat'], *(tuple(shown) if shown else (2 ** 62, 0)), limit + 1)).fetchall()
        return {'chat_key': head['chat_key'], 'app': head['app'], 'from_ms': head['first_ms'], 'to_ms': head['last_ms'],
                'exchanges': conn.execute('SELECT COUNT(*) FROM exchanges WHERE chat=?', (head['chat'],)).fetchone()[0],
                'more': len(rows) > limit,
                'items': [{'exchange': r['exchange'], 'at_ms': r['at_ms'], 'who': r['who'], 'text': _said(r) or _unpack(r['body']), 'notice': not _said(r),
                           'cut_at': r['kept_chars'] if r['chars'] > r['kept_chars'] else None} for r in reversed(rows[:limit])]}
    finally:
        conn.close()


def forget(memory, *, project_id, exchanges=None, chat_key=None, everything=False):
    """Really forget: the named exchanges, one whole chat, or everything. The text and its index entries are
    removed and what they left in the file is overwritten and given back. Returns how many exchanges went.

    8.1.0: for an exchange and for a chat a mark without words stays (SCHEMA), so that bring_in leaves them out from
    then on. 'everything' removes the file; only where something was forgotten one by one before, it stays with
    nothing but those marks in it."""
    file = path(memory)
    if not os.path.isfile(file) or os.path.islink(file):
        return 0
    if everything:
        # Emptied through SQLite first (the pages are overwritten and the file rewritten), then the files go.
        conn = _open_write(memory, project_id)
        try:
            gone = conn.execute('SELECT COUNT(*) FROM exchanges').fetchone()[0]
            conn.execute('DELETE FROM exchanges')
            conn.execute('DELETE FROM chats')
            conn.execute("INSERT INTO words(words) VALUES ('delete-all')")
            conn.execute('COMMIT')
            conn.execute('VACUUM')
            conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
            if conn.execute('SELECT 1 FROM forgotten LIMIT 1').fetchone():
                return gone
        finally:
            conn.close()
        for name in GITIGNORE_LINES[::-1]:
            with contextlib.suppress(FileNotFoundError):
                os.remove(os.path.join(os.path.dirname(file), name))
        return gone
    conn = _open_write(memory, project_id)
    try:
        if chat_key is not None:
            rows = conn.execute('SELECT e.exchange, e.at_ms, e.who, e.body FROM exchanges e JOIN chats c ON c.chat=e.chat WHERE c.chat_key=?',
                                (chat_key,)).fetchall()
        else:
            ids = [int(value) for value in (exchanges or [])][:1000]
            rows = conn.execute('SELECT exchange, at_ms, who, body FROM exchanges WHERE exchange IN (' + ','.join('?' for _ in ids) + ')',
                                ids).fetchall() if ids else []
        marks = [(row['who'], _mark(row['who'], _unpack(row['body'])), row['at_ms']) for row in rows]
        if chat_key is not None and rows:
            marks.append(('*', chat_key, int(time.time() * 1000)))
        conn.executemany('INSERT OR IGNORE INTO forgotten VALUES (?,?,?)', marks)
        gone = _remove(conn, rows)
        conn.execute("INSERT INTO words(words) VALUES ('optimize')")
        conn.execute('COMMIT')
        conn.execute('PRAGMA incremental_vacuum')
        conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        return gone
    except BaseException:
        with contextlib.suppress(sqlite3.Error):
            conn.execute('ROLLBACK')
        raise
    finally:
        conn.close()


def status(memory, *, project_id=None, cap_mb=CAP_MB_DEFAULT):
    """Numbers for the project's page: whether there is a copy, how many chats and exchanges, how far back it
    goes, its size and whether it is near its cap. No text."""
    file = path(memory)
    out = {'present': False, 'chats': 0, 'exchanges': 0, 'from_ms': None, 'to_ms': None, 'bytes': 0,
           'cap_bytes': max(1, int(cap_mb)) * 1024 * 1024, 'near_cap': False}
    try:
        conn = _open_read(memory, project_id)
    except Unavailable as error:
        out['state'] = error.code
        return out
    except sqlite3.Error:
        out['state'] = 'BUSY'
        return out
    if conn is None:
        return out
    try:
        row = conn.execute('SELECT COUNT(*), MIN(at_ms), MAX(at_ms) FROM exchanges').fetchone()
        out.update(present=row[0] > 0, chats=conn.execute('SELECT COUNT(*) FROM chats').fetchone()[0], exchanges=row[0],
                   from_ms=row[1], to_ms=row[2])
    finally:
        conn.close()
    out['bytes'] = sum(os.path.getsize(file + suffix) for suffix in ('', '-wal') if os.path.isfile(file + suffix))
    out['near_cap'] = out['bytes'] >= WARN_SHARE * out['cap_bytes']
    return out
