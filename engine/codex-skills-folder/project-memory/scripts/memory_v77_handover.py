# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.7.0: the hand-over pack, a readable document of one project's memory for a teammate or client.

Read-only. The stores are read the way the control panel reads them (memory_v70_panel_data: the engine's own read
connections in a read transaction; never a write, a task, a lease or a ticket). What can go in, section by section:
the accepted decisions, the accepted rules, the open questions (proposals waiting for an OK and the questions recent
work noted), recent progress (what each recent chat did and what comes next, the open and the finished tasks) and
which app saved what. The person picks the sections.

Nothing internal goes in: no record or checkpoint IDs, versions, hashes, chat or task keys and no folder paths. IDs,
hashes and paths written inside the text are taken out as well: a path keeps only its last part, an ID of a record in
this memory becomes that record's summary in quotes, any other ID or hash becomes "(internal reference)".
A privacy check runs on what is left: anything that looks like an email address, a phone number, an account or card
number or a password or key is listed, and taken out of the document unless the person chose to keep it (by the
finding's id). A secret the engine already blanked when it was saved ("[REDACTED]") reads "[secret removed]".

Output: Markdown and a standalone HTML page (no script, nothing fetched from anywhere) that prints well and can be
saved as a PDF from the browser, plus the same document as data for the control panel's preview.
"""
from __future__ import annotations

import hashlib
import html
import importlib.util
import os
from pathlib import Path
import re
import time

SECTIONS = (
    ('decisions', 'Decisions'),
    ('rules', 'Rules'),
    ('open', 'Open questions'),
    ('progress', 'Recent progress'),
    ('apps', 'Which app saved what'),
)
SECTION_IDS = tuple(key for key, _ in SECTIONS)
INTROS = {
    'decisions': 'What this project has decided. Each one was accepted, so the work follows it.',
    'rules': 'The rules the work keeps to. Each one was accepted.',
    'open': 'What still needs an answer: proposals waiting for an OK, and questions noted in recent work.',
    'progress': 'The latest work, newest first: what each recent chat did and what comes next, then the tasks.',
    'apps': 'What each app saved in this memory, and when it first and last saved here.',
}
HOW_TO_READ = ('Decisions and rules are what this project has agreed. Open questions still need an answer. '
               'Recent progress shows the latest work, newest first.')
RECENT_DAYS = 30
MAX_CHATS = 12               # recent chats in Recent progress (the newest checkpoint of each)
MAX_QUESTIONS = 20           # questions noted in recent work
MAX_TASKS = 30               # open tasks, and tasks finished lately
MAX_CHECKPOINTS = 400        # the newest checkpoints read for progress and questions
MAX_KEEP = 1000
REFERENCE = '(internal reference)'
FINDING_ID = re.compile(r'[0-9a-f]{12}')
DAY_MS = 86400000

APP_LABEL = {'codex': 'Codex', 'code': 'Claude Code', 'cowork': 'Claude Cowork', 'panel': 'The control panel',
             'cli': 'The command line', 'other': 'Another app'}
APP_ORDER = ('codex', 'code', 'cowork', 'cli', 'panel', 'other')
DONE = {'done', 'completed', 'complete', 'closed', 'finished', 'resolved'}
ENDED = {'superseded', 'rejected', 'deleted', 'retired'}
KINDS = {
    'email': ('Email address', '[email removed]'),
    'phone': ('Phone number', '[phone number removed]'),
    'account': ('Account number', '[account number removed]'),
    'card': ('Card number', '[card number removed]'),
    'secret': ('Password or key', '[secret removed]'),
}

_DATA = None


def _panel_data():
    """The control panel's reader (memory_v70_panel_data), loaded once from this folder."""
    global _DATA
    if _DATA is None:
        spec = importlib.util.spec_from_file_location('pm770_handover_panel_data',
                                                      Path(__file__).with_name('memory_v70_panel_data.py'))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _DATA = module
    return _DATA


# ---------------------------------------------------------------- dates and small words
MONTHS = ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec')


def _day(ms):
    """5 Nov 2026, in this computer's time zone; '' when unknown."""
    if type(ms) is not int or ms <= 0:
        return ''
    try:
        t = time.localtime(ms / 1000)
    except (OverflowError, OSError, ValueError):
        return ''
    return '%d %s %d' % (t.tm_mday, MONTHS[t.tm_mon - 1], t.tm_year)


def _when(ms):
    """5 Nov 2026 at 14:20."""
    day = _day(ms)
    if not day:
        return ''
    t = time.localtime(ms / 1000)
    return '%s at %02d:%02d' % (day, t.tm_hour, t.tm_min)


def _app_phrase(app):
    label = APP_LABEL.get(app, APP_LABEL['other'])
    return label if app in ('codex', 'code', 'cowork') else label[0].lower() + label[1:]


def _topic(record):
    """A record's topic as words ('dark-mode' reads 'Dark mode'); None when it has none. Never a task's key."""
    for source in (record.get('topic_keys') or [], record.get('tags') or []):
        for value in source:
            words = re.sub(r'[-_]+', ' ', str(value)).strip()
            if words:
                return words[0].upper() + words[1:]
    return None


def _short(text, n):
    text = ' '.join(str(text or '').split())
    return text if len(text) <= n else text[:n - 1].rstrip(' ,;:') + '…'


def _plain(text):
    """Text from the store: line ends kept, trailing spaces and empty edges dropped."""
    lines = [line.rstrip() for line in str(text or '').replace('\r\n', '\n').replace('\r', '\n').split('\n')]
    return '\n'.join(lines).strip()


# ---------------------------------------------------------------- nothing internal: IDs, hashes and paths
_PATH_HEADS = 'Users|home|private|var|tmp|Volumes|opt|etc|usr|Library|Applications|mnt|srv|root|System|Documents'
_PART = r'[^/\\\s"\'<>|`]+'
# a folder in the middle may have spaces in its name when each next word starts with a capital or a digit
# ("Tide Notes"), so a path followed by ordinary words ("/Users/alex home and/or") keeps the words
_INNER = _PART + r'(?: [A-Z0-9][^/\\\s"\'<>|`]*){0,3}'
PATHS = (
    re.compile(r'(?:\bfile://)?(?<![\w.~-])/(?:' + _PATH_HEADS + r')(?:/' + _INNER + r'(?=/))*/' + _PART + r'/?'),
    re.compile(r'(?<![\w.~/\\-])~(?:[/\\]' + _INNER + r'(?=[/\\]))*[/\\]' + _PART + r'[/\\]?'),
    re.compile(r'(?<![\w])[A-Za-z]:[\\/](?:' + _INNER + r'[\\/](?=\S))*' + _PART + r'[\\/]?'),
    re.compile(r'(?<![\w\\])\\\\' + _PART + r'(?:\\' + _INNER + r'(?=\\))*\\' + _PART + r'\\?'),
)
TOKEN = re.compile(r'(?<![\w.-])[A-Za-z][\w.:-]*[-_][\w.:-]*[A-Za-z0-9](?![\w-])')
LOOKS_LIKE_ID = re.compile(r'[A-Za-z][A-Za-z0-9]*[-_][\w.:-]*[A-Za-z0-9]')
PREFIXED_ID = re.compile(r'(?:REQ|EVT|ACT|CP|CTX|RCPT|JOB|TASK|DEC|RULE|NOTE|STEP|SRC|WT)-[A-Za-z0-9][\w.:-]*')
UUID = re.compile(r'(?i)(?<![0-9a-z-])[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(?![0-9a-z])')
HASH = re.compile(r'(?i)(?<![0-9a-z])(?:sha256:)?[0-9a-f]{32,}(?![0-9a-z])')
REDACTED = re.compile(r'\[REDACTED\]')


class _Internal:
    """Takes internal references out of free text, and counts what it took out."""

    def __init__(self, names):
        self.names = names            # record and task IDs in this memory: a record's summary, or None
        self.references = 0
        self.paths = 0

    def _path(self, match):
        text = match.group(0)
        tail = ''
        while text and text[-1] in '.,;:!?)]}':
            tail, text = text[-1] + tail, text[:-1]
        parts = [p for p in re.split(r'[\\/]+', text) if p and p not in ('file:', '~')]
        self.paths += 1
        last = parts[-1] if parts else ''
        return (last if last and not re.fullmatch(r'[A-Za-z]:', last) else 'a folder') + tail

    def _token(self, match):
        text = match.group(0)
        tail = ''
        while text and text[-1] in '.:':
            tail, text = text[-1] + tail, text[:-1]
        if text in self.names:
            self.references += 1
            name = self.names[text]
            return ('“' + _short(name, 60) + '”' if name else REFERENCE) + tail
        if PREFIXED_ID.fullmatch(text):
            self.references += 1
            return REFERENCE + tail
        return match.group(0)

    def _counted(self, match):
        self.references += 1
        return REFERENCE

    def clean(self, text):
        text = _plain(text)
        if not text:
            return ''
        for pattern in PATHS:
            text = pattern.sub(self._path, text)
        text = TOKEN.sub(self._token, text)
        text = UUID.sub(self._counted, text)
        text = HASH.sub(self._counted, text)
        return REDACTED.sub(KINDS['secret'][1], text)


def _an_id(value):
    """An ID as chats write them (letters, then a dash or underscore, with a capital or a digit somewhere), so a
    record named like ordinary words ("sync-policy") never changes ordinary text."""
    return (isinstance(value, str) and len(value) >= 4 and LOOKS_LIKE_ID.fullmatch(value) is not None
            and re.search(r'[A-Z0-9]', value) is not None)


def _id_names(records, checkpoints):
    """The IDs that may appear in this memory's text: records (their summary stands in for them), tasks and
    checkpoints."""
    names = {}
    for record in records:
        rid = record.get('id')
        if _an_id(rid):
            names[rid] = None if record.get('request') else _short(_plain(record.get('summary')), 60) or None
        if _an_id(record.get('task_id')):
            names.setdefault(record['task_id'], None)
    for cp in checkpoints:
        task = ((cp.get('payload') or {}).get('scope') or {}).get('task_id')
        if _an_id(task):
            names.setdefault(task, None)
        if _an_id(cp.get('id')):
            names.setdefault(cp['id'], None)
    # a summary that is itself only an ID says nothing
    for key, name in list(names.items()):
        if name and (TOKEN.fullmatch(name) or UUID.search(name) or HASH.search(name)):
            names[key] = None
    return names


# ---------------------------------------------------------------- the privacy check
EMAIL = re.compile(r'(?<![\w.%+-])[A-Za-z0-9][A-Za-z0-9._%+-]{0,63}@[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}[A-Za-z0-9])?'
                   r'(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}[A-Za-z0-9])?)*\.[A-Za-z]{2,24}(?![\w-])')
PHONE = re.compile(r'(?<![\w+/.:-])(?:\+|\(\+?)?\d[\d \t().-]{5,22}\d(?![\w/:-])')
PHONE_WORDS = re.compile(r'(?i)\b(?:phone|phone number|tel|telephone|mobile|mob|cell|whatsapp|call|fax|ring|sms|text)'
                         r'\b[\s.:#-]*(?:on|at|me on|us on|me at|us at)?[\s.:#-]*$')
IBAN = re.compile(r'\b[A-Z]{2}\d{2}(?:[ -]?[A-Z0-9]){11,30}\b')
CARD = re.compile(r'(?<![\d-])(?:\d[ -]?){12,18}\d(?![\d-])')
ACCOUNT = re.compile(r'(?i)\b(?:account|acct|a/c|iban|sort\s+code|routing|bsb|bank)'
                     r'(?:\s+(?:no\.?|number|num|nr\.?|#))?\s*[:#=]?\s*(?-i:(\d[\d -]{4,30}\d|[A-Z]{2,6}\d[\dA-Z -]{4,30}[\dA-Z]))')


def _key_like(value):
    """A value after "password:" or "token=" that is key-like (digits, mixed case or symbols, or long), not a word."""
    return value.lower() not in _SECRET_WORDS and (
        len(value) >= 12 or any(c.isdigit() for c in value) or any(not c.isalnum() for c in value)
        or (any(c.islower() for c in value) and any(c.isupper() for c in value[1:])))


_SECRET_WORDS = {'password', 'passwd', 'passphrase', 'passcode', 'secret', 'token', 'pwd', 'apikey'}
SECRETS = (
    # (pattern, the group that is the secret (0: all of it), a check the found value must pass or None)
    (re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----', re.S), 0, None),
    (re.compile(r'(?i)\bBearer\s+([A-Za-z0-9._~+/=-]{12,})'), 1, None),
    (re.compile(r'(?i)\b(?:api[_-]?key|apikey|password|passwd|passphrase|passcode|secret|client[_-]?secret|'
                r'access[_-]?token|auth[_-]?token|refresh[_-]?token|token|pwd)\b\s*(?:is|was)?\s*[:=]?\s*'
                r'(["\']?)([^\s,;"\'<>()\[\]{}]*[^\s,;.:!?"\'<>()\[\]{}])\1'), 2,
     lambda value: len(value) >= 6 and _key_like(value)),
    (re.compile(r'(?i)\b(?:https?|ftp|postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|amqp)://([^\s/@:]+:[^\s/@]+)@'), 1, None),
    (re.compile(r'\bsk-[A-Za-z0-9_-]{16,}'), 0, None),
    (re.compile(r'\b(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{16,}\b'), 0, None),
    (re.compile(r'\bgh[pousr]_[A-Za-z0-9]{20,}\b'), 0, None),
    (re.compile(r'\bglpat-[A-Za-z0-9_-]{20,}\b'), 0, None),
    (re.compile(r'\bxox[abprs]-[A-Za-z0-9-]{10,}\b'), 0, None),
    (re.compile(r'\bAKIA[0-9A-Z]{16}\b'), 0, None),
    (re.compile(r'\bAIza[0-9A-Za-z_-]{30,}\b'), 0, None),
    (re.compile(r'\b(?:npm|hf)_[A-Za-z0-9]{30,}\b'), 0, None),
    (re.compile(r'\bshp(?:at|ss|ca|pa)_[A-Fa-f0-9]{32}\b'), 0, None),
    (re.compile(r'\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b'), 0, None),
)
LONG_KEY = re.compile(r'(?<![\w/+=-])[A-Za-z0-9_+=-]{32,}(?![\w/+=-])')


def _luhn(digits):
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = ord(ch) - 48
        if i % 2:
            n = n * 2 - 9 if n > 4 else n * 2
        total += n
    return total % 10 == 0


def _card_ok(digits):
    """A card number: its check digit and a card network's number pattern (so a 13-digit timestamp is not one)."""
    size = len(digits)
    if not 13 <= size <= 19 or not _luhn(digits):
        return False
    p2, p3, p4, p6 = int(digits[:2]), int(digits[:3]), int(digits[:4]), int(digits[:6])
    return bool((digits[0] == '4' and size in (13, 16, 19))
                or ((51 <= p2 <= 55 or 2221 <= p4 <= 2720) and size == 16)
                or (p2 in (34, 37) and size == 15)
                or ((p4 == 6011 or p2 == 65 or 644 <= p3 <= 649 or 622126 <= p6 <= 622925) and 16 <= size <= 19)
                or ((p2 in (36, 38, 39) or 300 <= p3 <= 305) and 14 <= size <= 19)
                or (3528 <= p4 <= 3589 and 16 <= size <= 19)
                or (p2 == 62 and 16 <= size <= 19)
                or ((p2 == 50 or 56 <= p2 <= 69) and 13 <= size <= 19))


def _iban_ok(text):
    value = re.sub(r'[ -]', '', text).upper()
    if not 15 <= len(value) <= 34 or not (value[:2].isalpha() and value[2:4].isdigit()):
        return False
    try:
        return int(''.join(str(int(ch, 36)) for ch in value[4:] + value[:4])) % 97 == 1
    except ValueError:
        return False


def _phone_ok(text, before):
    """A phone number, not a date, a version, a network address or a list of numbers: it starts with + or 00, has
    a word like "phone" or "call" just before it, starts with a 0 like a number dialled at home, has its area code
    in brackets, or is written 555-123-4567."""
    digits = re.sub(r'\D', '', text)
    lead = text.lstrip('(')
    if lead.startswith('+') or lead.startswith('00'):
        return 8 <= len(digits) <= 15
    if not 7 <= len(digits) <= 15:
        return False
    if re.fullmatch(r'\d{4}[-./]\d{1,2}[-./]\d{1,2}|\d{1,2}[-./]\d{1,2}[-./]\d{2,4}', text):
        return False                                     # a date
    if re.fullmatch(r'\d{1,3}(?:\.\d{1,3}){3}', text):
        return False                                     # a network address
    if '.' in text and not re.fullmatch(r'\(?\d{3}\)?\.\d{3}\.\d{4}', text):
        return False                                     # a version or a decimal number
    if PHONE_WORDS.search(before[-32:]):
        return True
    if lead.startswith('0'):
        return 9 <= len(digits) <= 12
    if re.match(r'\(\d{2,4}\)', text):
        return 8 <= len(digits) <= 12
    return re.fullmatch(r'\d{3}-\d{3}-\d{4}', text) is not None


def _strong_key(text):
    if len(text) < 32 or re.fullmatch(r'[0-9a-fA-F]+', text):
        return False
    upper, lower, digit = (sum(1 for c in text if test(c)) for test in (str.isupper, str.islower, str.isdigit))
    return upper >= 3 and lower >= 3 and digit >= 3


def scan(text):
    """Every piece of the text that looks private, as (start, end, kind), earliest first, never overlapping.
    Secrets are looked for first, then card, account and bank numbers, then emails, then phone numbers."""
    taken = []

    def free(a, b):
        return all(b <= x or a >= y for x, y, _ in taken)

    def add(a, b, kind):
        if a < b and free(a, b):
            taken.append((a, b, kind))
    for pattern, group, check in SECRETS:
        for m in pattern.finditer(text):
            if check is None or check(m.group(group)):          # "password: tomorrow" is a word, not a secret
                add(m.start(group), m.end(group), 'secret')
    for m in LONG_KEY.finditer(text):
        if _strong_key(m.group(0)):
            add(m.start(), m.end(), 'secret')
    for m in CARD.finditer(text):
        if _card_ok(re.sub(r'\D', '', m.group(0))):
            add(m.start(), m.end(), 'card')
    for m in IBAN.finditer(text):
        if _iban_ok(m.group(0)):
            add(m.start(), m.end(), 'account')
    for m in ACCOUNT.finditer(text):
        value = m.group(1).rstrip(' -')
        if len(re.sub(r'\D', '', value)) >= 5:
            add(m.start(1), m.start(1) + len(value), 'account')
    for m in EMAIL.finditer(text):
        add(m.start(), m.end(), 'email')
    for m in PHONE.finditer(text):
        value, start = m.group(0), m.start()
        while value and value[-1] in ' \t.-(':
            value = value[:-1]
        if value.startswith('(') and ')' not in value:
            value, start = value[1:], start + 1
        if value.endswith(')') and '(' not in value:
            value = value[:-1]
        if value and _phone_ok(value, text[:start]):
            add(start, start + len(value), 'phone')
    return sorted(taken)


def finding_id(kind, value):
    """The same email, number or key found again (anywhere, any time) has the same id."""
    norm = value.lower() if kind == 'email' else re.sub(r'\D', '', value) if kind in ('phone', 'account', 'card') else value
    return hashlib.sha256((kind + '\0' + norm).encode('utf-8')).hexdigest()[:12]


def _shown(kind, value):
    """What the control panel shows of a finding: emails and phone numbers in full (the person decides on them),
    the last four of a number, the ends of a key."""
    if kind in ('email', 'phone'):
        return value
    if kind in ('account', 'card'):
        tail = re.sub(r'[\s-]', '', value)[-4:]
        return '•••• ' + tail
    flat = ' '.join(value.split())
    return (flat[:4] + '…' + flat[-2:] if len(flat) > 10 else '…') + ' (' + str(len(flat)) + ' characters)'


# ---------------------------------------------------------------- reading the memory
def _checkpoints(reader, limit=MAX_CHECKPOINTS):
    """The newest checkpoints (their app, when, and their text fields) and every app's checkpoint count."""
    data = _panel_data()
    out, per_app = [], {}
    with reader.continuity() as conn:
        rows = conn.execute('SELECT checkpoint_id,host_session_key,created_ts,payload_json FROM checkpoints '
                            'ORDER BY created_ts DESC LIMIT ?', (limit,)).fetchall()
        counts = conn.execute('SELECT host_session_key,COUNT(*),MIN(created_ts),MAX(created_ts) FROM checkpoints '
                              'GROUP BY host_session_key').fetchall()
    for row in rows:
        payload = data._loads(row['payload_json'], {}) or {}
        out.append({'id': row['checkpoint_id'], 'chat': row['host_session_key'], 'app': data.app_of(row['host_session_key']),
                    'created_ms': data._ts_ms(row['created_ts']), 'payload': payload if isinstance(payload, dict) else {}})
    for key, count, first, last in counts:
        app = data.app_of(key)
        entry = per_app.setdefault(app, {'checkpoints': 0, 'first': None, 'last': None})
        entry['checkpoints'] += count
        for name, value, pick in (('first', data._ts_ms(first), min), ('last', data._ts_ms(last), max)):
            if value is not None:
                entry[name] = value if entry[name] is None else pick(entry[name], value)
    return out, per_app


def _texts(value):
    """A checkpoint field's texts: a string, or a list of strings or of {"summary": ...}."""
    items = value if isinstance(value, list) else [value]
    out = []
    for item in items[:40]:
        if isinstance(item, dict):
            item = item.get('summary')
        if isinstance(item, str) and item.strip():
            out.append(item)
    return out


def _entry(clean, title, text='', why='', lines=(), meta=''):
    return {'title': clean(title) or '(no summary)', 'text': clean(text), 'why': clean(why),
            'lines': [[label, clean(value)] for label, value in lines if clean(value)], 'meta': meta}


def _knowledge_entry(clean, record):
    accepted = record.get('accepted_ms') or record.get('created_ms')
    meta = 'Saved by ' + _app_phrase(record.get('app'))
    if accepted:
        meta += ' · accepted ' + _day(accepted) + (' in the control panel' if record.get('approved_by') == 'control_panel' else '')
    return _entry(clean, record.get('summary'), record.get('body'), record.get('rationale'), meta=meta)


def _grouped(clean, records):
    """Entries grouped by topic (the biggest first, the newest first inside), or one group when there are no topics."""
    newest = sorted(records, key=lambda r: -(r.get('accepted_ms') or r.get('created_ms') or 0))
    groups = {}
    for record in newest:
        groups.setdefault(_topic(record), []).append(record)
    if len(groups) <= 1:
        only = next(iter(groups), None)
        return [{'title': clean(only) if only else None, 'entries': [_knowledge_entry(clean, r) for r in newest]}]
    order = sorted(groups, key=lambda k: (k is None, -len(groups[k]), str(k).lower()))
    return [{'title': clean(key) if key else 'Other', 'entries': [_knowledge_entry(clean, r) for r in groups[key]]}
            for key in order]


def _sections(records, checkpoints, per_app, clean, now_ms, recent_days):
    """Every section with its entries (built from what was read), and each one's count."""
    since = now_ms - recent_days * DAY_MS
    knowledge = [r for r in records if r.get('kind') in ('decision', 'constraint') and not r.get('request')]
    accepted = [r for r in knowledge if r.get('status') != 'proposed' and r.get('status') not in ENDED and not r.get('deleted_ms')]
    waiting = sorted((r for r in knowledge if r.get('status') == 'proposed' and not r.get('deleted_ms')),
                     key=lambda r: -(r.get('created_ms') or 0))
    decisions = [r for r in accepted if r['kind'] == 'decision']
    rules = [r for r in accepted if r['kind'] == 'constraint']
    out = {}
    out['decisions'] = {'groups': _grouped(clean, decisions) if decisions else [], 'count': len(decisions)}
    out['rules'] = {'groups': _grouped(clean, rules) if rules else [], 'count': len(rules)}
    # open questions: proposals waiting for an OK, then the questions the newest checkpoint of each recent chat noted
    latest = {}
    for cp in checkpoints:                                  # newest first
        if cp['created_ms'] and cp['created_ms'] >= since and cp['chat'] not in latest:
            latest[cp['chat']] = cp
    chats = sorted(latest.values(), key=lambda c: -c['created_ms'])
    questions, seen = [], set()
    for cp in chats:
        for text in _texts(cp['payload'].get('open_questions')):
            key = ' '.join(text.casefold().split())
            if key in seen:
                continue
            seen.add(key)
            questions.append(_entry(clean, text, meta='Noted ' + _day(cp['created_ms']) + ' · ' + _app_phrase(cp['app'])))
    questions = questions[:MAX_QUESTIONS]
    groups = []
    if waiting:
        groups.append({'title': 'Waiting for an OK', 'entries': [
            _entry(clean, r.get('summary'), r.get('body'), r.get('rationale'),
                   meta=('Proposed decision' if r['kind'] == 'decision' else 'Proposed rule') + ' · '
                   + _day(r.get('created_ms')) + ' · saved by ' + _app_phrase(r.get('app'))) for r in waiting]})
    if questions:
        groups.append({'title': 'Noted in recent work', 'entries': questions, 'compact': True})
    out['open'] = {'groups': groups, 'count': len(waiting) + len(questions)}
    # recent progress: the newest checkpoint of each recent chat, then the tasks
    progress = []
    for cp in chats[:MAX_CHATS]:
        p = cp['payload']
        objective = next(iter(_texts(p.get('objective'))), '') or next(iter(_texts(p.get('current_subtask'))), '')
        doing = next(iter(_texts(p.get('current_subtask'))), '')
        lines = [('Done', x) for x in _texts(p.get('last_completed'))[:3]]
        if doing and doing != objective:
            lines.append(('Working on', doing))
        lines += [('Next', x) for x in _texts(p.get('exact_next_action'))[:2]]
        progress.append(_entry(clean, objective or 'A chat’s work', lines=lines,
                               meta=_when(cp['created_ms']) + ' · ' + _app_phrase(cp['app'])))
    tasks = [r for r in records if r.get('kind') == 'task' and not r.get('request') and not r.get('deleted_ms')]
    still = sorted((r for r in tasks if str(r.get('status')).lower() not in DONE | ENDED),
                   key=lambda r: -(r.get('updated_ms') or 0))[:MAX_TASKS]
    done = sorted((r for r in tasks if str(r.get('status')).lower() in DONE and (r.get('updated_ms') or 0) >= since),
                  key=lambda r: -(r.get('updated_ms') or 0))[:MAX_TASKS]
    groups = []
    if progress:
        groups.append({'title': 'Lately in chats', 'entries': progress})
    if still:
        groups.append({'title': 'Still to do', 'compact': True, 'entries': [
            _entry(clean, r.get('summary'), meta='Since ' + _day(r.get('created_ms')) + ' · ' + _app_phrase(r.get('app'))) for r in still]})
    if done:
        groups.append({'title': 'Done lately', 'compact': True, 'entries': [
            _entry(clean, r.get('summary'), meta='Done ' + _day(r.get('updated_ms')) + ' · ' + _app_phrase(r.get('app'))) for r in done]})
    out['progress'] = {'groups': groups, 'count': len(progress) + len(still) + len(done)}
    # which app saved what: what each app started, and its checkpoints
    table = {}

    def row(app):
        return table.setdefault(app, {'decisions': 0, 'rules': 0, 'waiting': 0, 'notes': 0, 'checkpoints': 0,
                                      'first': None, 'last': None})

    def seen_at(entry, ms):
        if ms:
            entry['first'] = ms if entry['first'] is None else min(entry['first'], ms)
            entry['last'] = ms if entry['last'] is None else max(entry['last'], ms)
    sort_of = {}
    for name, group in (('decisions', decisions), ('rules', rules), ('waiting', waiting)):
        for r in group:
            sort_of[id(r)] = name
    for r in records:
        if r.get('request'):
            continue
        entry = row(r.get('app') if r.get('app') in APP_LABEL else 'other')
        if id(r) in sort_of:
            entry[sort_of[id(r)]] += 1
        elif r.get('kind') in ('step', 'task', 'artifact'):
            entry['notes'] += 1
        seen_at(entry, r.get('created_ms'))
    for app, got in per_app.items():
        entry = row(app if app in APP_LABEL else 'other')
        entry['checkpoints'] += got['checkpoints']
        seen_at(entry, got['first'])
        seen_at(entry, got['last'])
    approved = sum(1 for r in knowledge if r.get('approved_by') == 'control_panel')
    head = ['App', 'Decisions', 'Rules', 'Waiting for an OK', 'Notes and tasks', 'Checkpoints', 'First save', 'Last save']
    rows = [[APP_LABEL[app], str(t['decisions']), str(t['rules']), str(t['waiting']), str(t['notes']), str(t['checkpoints']),
             _day(t['first']) or '-', _day(t['last']) or '-'] for app in APP_ORDER if app in table for t in [table[app]]]
    notes = []
    if approved:
        notes.append(('One decision or rule was' if approved == 1 else str(approved) + ' decisions and rules were')
                     + ' accepted by the person in the control panel.')
    out['apps'] = {'table': {'head': head, 'rows': rows, 'numeric': [1, 2, 3, 4, 5]}, 'notes': notes, 'count': len(rows)}
    return out


# ---------------------------------------------------------------- the free text of a document, one slot at a time
def _each_text(doc, fn):
    """Calls fn(text, where) on every piece of text that came from the memory, and keeps what it returns. The
    titles, intros, dates and app names the pack writes itself are not memory text and are left as they are."""
    doc['project'] = fn(doc['project'], 'The title')
    for section in doc['sections']:
        for group in section.get('groups') or []:
            if group.get('title') and section['id'] in ('decisions', 'rules'):
                group['title'] = fn(group['title'], section['title'] + ': a topic')
            for entry in group['entries']:
                where = section['title'] + ': ' + _short(entry['title'], 60)
                entry['title'] = fn(entry['title'], where)
                entry['text'] = fn(entry['text'], where)
                entry['why'] = fn(entry['why'], where)
                for line in entry['lines']:
                    line[1] = fn(line[1], where)


def _privacy(doc, keep):
    """The findings, in the order they appear, and the document with every finding not kept taken out."""
    found = {}

    def look(text, where):
        for a, b, kind in scan(text):
            value = text[a:b]
            key = finding_id(kind, value)
            item = found.get(key)
            if item is None:
                found[key] = {'id': key, 'kind': kind, 'label': KINDS[kind][0], 'shown': _shown(kind, value),
                              'places': 1, 'where': where, 'kept': key in keep}
            else:
                item['places'] += 1
        return text
    _each_text(doc, look)
    removed = [0]

    def take_out(text, where):
        spans = [(a, b, kind) for a, b, kind in scan(text) if finding_id(kind, text[a:b]) not in keep]
        for a, b, kind in reversed(spans):
            text = text[:a] + KINDS[kind][1] + text[b:]
            removed[0] += 1
        return text
    _each_text(doc, take_out)
    return list(found.values()), removed[0]


# ---------------------------------------------------------------- Markdown and HTML
_MD_CHARS = re.compile(r'([\\`*_<>#|~])')       # square brackets stay: "[email removed]" reads as it is


def _md(text):
    """Memory text as Markdown that shows exactly that text: marks escaped, line breaks kept."""
    out = []
    for line in _MD_CHARS.sub(r'\\\1', text).split('\n'):
        line = re.sub(r'^(\s*)([-+])(\s|$)', r'\1\\\2\3', line)
        line = re.sub(r'^(\s*)(\d+)([.)])(\s|$)', r'\1\2\\\3\4', line)
        line = re.sub(r'^(\s*)(=+|-+)\s*$', r'\1\\\2', line)
        out.append(line)
    paragraphs = re.split(r'\n\s*\n', '\n'.join(out))
    return '\n\n'.join('  \n'.join(p.split('\n')) for p in paragraphs if p.strip())


def _md_line(text):
    return _md(' '.join(text.split()))


def markdown(doc):
    out = ['# ' + _md_line(doc['project']), '', '**Hand-over pack** · made on ' + doc['made'] + ' from this project’s memory', '',
           HOW_TO_READ, '']
    if doc['sections']:
        out += ['In this pack: ' + ' · '.join(s['title'] + (' (' + str(s['count']) + ')' if s['id'] != 'apps' else '')
                                               for s in doc['sections']), '']
    else:
        out += ['No sections were picked.', '']
    for section in doc['sections']:
        out += ['## ' + section['title'], '', section['intro'], '']
        if section['id'] == 'apps':
            table = section['table']
            if table['rows']:
                out.append('| ' + ' | '.join(table['head']) + ' |')
                out.append('|' + '|'.join('---:' if i in table['numeric'] else '---' for i in range(len(table['head']))) + '|')
                out += ['| ' + ' | '.join(cell.replace('|', '\\|') for cell in r) + ' |' for r in table['rows']]
                out.append('')
            else:
                out += ['Nothing saved here yet.', '']
            out += [n for note in section['notes'] for n in (note, '')]
            continue
        if not section['groups']:
            out += ['Nothing here yet.', '']
        for group in section['groups']:
            if group.get('title'):
                out += ['### ' + _md_line(group['title']), '']
            if group.get('compact'):
                out += ['- ' + _md_line(e['title']) + (' *(' + e['meta'] + ')*' if e['meta'] else '') for e in group['entries']]
                out.append('')
                continue
            for e in group['entries']:
                out += ['**' + _md_line(e['title']) + '**', '']
                if e['text']:
                    out += [_md(e['text']), '']
                if e['why']:
                    out += ['Why: ' + _md(e['why']), '']
                if e['lines']:
                    out += ['- ' + label + ': ' + _md_line(value) for label, value in e['lines']]
                    out.append('')
                if e['meta']:
                    out += ['*' + e['meta'] + '*', '']
    out += ['---', '', doc['footer'], '']
    return '\n'.join(out)


def _h(text):
    return html.escape(text, quote=True)


def _h_block(text):
    paragraphs = [p for p in re.split(r'\n\s*\n', text) if p.strip()]
    return ''.join('<p>' + '<br>'.join(_h(line) for line in p.split('\n')) + '</p>' for p in paragraphs)


STYLE = """
:root{color-scheme:light}
*{box-sizing:border-box}
body{margin:0;background:#f4f2ed;color:#1d2433;font:16px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif}
main{max-width:780px;margin:0 auto;padding:44px 28px 64px;background:#fff;min-height:100vh}
header{border-bottom:2px solid #1d2433;padding-bottom:16px;margin-bottom:20px}
.kicker{margin:0;font-size:12.5px;font-weight:600;letter-spacing:.12em;text-transform:uppercase;color:#5b6475}
h1{margin:6px 0 4px;font-size:32px;line-height:1.15;overflow-wrap:anywhere}
.made{margin:0;color:#5b6475;font-size:14px}
.how{margin:16px 0 8px;color:#384152}
nav{font-size:14px;color:#384152;background:#f3f1ec;border-radius:8px;padding:10px 14px;margin:0 0 8px}
h2{margin:36px 0 6px;font-size:22px;border-bottom:1px solid #d9d6cf;padding-bottom:6px}
h2 small{font-weight:400;color:#5b6475;font-size:15px}
.intro{margin:0 0 12px;color:#5b6475;font-size:14.5px}
h3{margin:22px 0 10px;font-size:16.5px;color:#384152}
article{margin:0 0 14px;padding:0 0 12px;border-bottom:1px dashed #e1ded6;break-inside:avoid}
article h4{margin:0 0 6px;font-size:16px;overflow-wrap:anywhere}
article p{margin:0 0 6px;overflow-wrap:anywhere}
.why{color:#384152}
.why b{font-weight:600}
ul{margin:4px 0 10px;padding-left:22px}
li{margin:0 0 4px;overflow-wrap:anywhere}
.meta{font-size:13px;color:#6b7383}
.empty{color:#6b7383;font-style:italic}
.tablewrap{overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:14px}
th,td{border-bottom:1px solid #e1ded6;padding:6px 8px;text-align:left;white-space:nowrap}
th{font-weight:600;color:#384152}
.n{text-align:right}
footer{margin-top:40px;font-size:13px;color:#6b7383;border-top:1px solid #d9d6cf;padding-top:12px}
@media print{body{background:#fff}main{max-width:none;padding:0;min-height:0}nav{background:none;border:1px solid #d9d6cf}
h2,h3{break-after:avoid}}
@page{margin:18mm}
"""


def html_page(doc):
    parts = ['<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n',
             '<meta name="viewport" content="width=device-width,initial-scale=1">\n',
             '<title>' + _h(doc['project']) + ': hand-over pack</title>\n<style>' + STYLE + '</style>\n</head>\n<body>\n<main>\n',
             '<header><p class="kicker">Hand-over pack</p><h1>' + _h(doc['project']) + '</h1>',
             '<p class="made">Made on ' + _h(doc['made']) + ' from this project’s memory.</p></header>\n',
             '<p class="how">' + _h(HOW_TO_READ) + '</p>\n']
    if doc['sections']:
        parts.append('<nav>In this pack: ' + ' · '.join(_h(s['title']) + (' (' + str(s['count']) + ')' if s['id'] != 'apps' else '')
                                                        for s in doc['sections']) + '</nav>\n')
    else:
        parts.append('<p class="empty">No sections were picked.</p>\n')
    for section in doc['sections']:
        count = '' if section['id'] == 'apps' else ' <small>' + str(section['count']) + '</small>'
        parts.append('<section>\n<h2>' + _h(section['title']) + count + '</h2>\n<p class="intro">' + _h(section['intro']) + '</p>\n')
        if section['id'] == 'apps':
            table = section['table']
            if table['rows']:
                cls = lambda i: ' class="n"' if i in table['numeric'] else ''  # noqa: E731
                parts.append('<div class="tablewrap"><table><thead><tr>' + ''.join('<th%s>%s</th>' % (cls(i), _h(c)) for i, c in enumerate(table['head']))
                             + '</tr></thead><tbody>' + ''.join('<tr>' + ''.join('<td%s>%s</td>' % (cls(i), _h(c)) for i, c in enumerate(r)) + '</tr>'
                                                                 for r in table['rows']) + '</tbody></table></div>\n')
            else:
                parts.append('<p class="empty">Nothing saved here yet.</p>\n')
            parts += ['<p>' + _h(note) + '</p>\n' for note in section['notes']]
            parts.append('</section>\n')
            continue
        if not section['groups']:
            parts.append('<p class="empty">Nothing here yet.</p>\n')
        for group in section['groups']:
            if group.get('title'):
                parts.append('<h3>' + _h(group['title']) + '</h3>\n')
            if group.get('compact'):
                parts.append('<ul>' + ''.join('<li>' + _h(e['title']) + (' <span class="meta">(' + _h(e['meta']) + ')</span>' if e['meta'] else '')
                                              + '</li>' for e in group['entries']) + '</ul>\n')
                continue
            for e in group['entries']:
                parts.append('<article><h4>' + _h(e['title']) + '</h4>' + _h_block(e['text'])
                             + ('<p class="why"><b>Why:</b> ' + '<br>'.join(_h(x) for x in e['why'].split('\n')) + '</p>' if e['why'] else '')
                             + ('<ul>' + ''.join('<li><b>' + _h(label) + ':</b> ' + _h(value) + '</li>' for label, value in e['lines']) + '</ul>' if e['lines'] else '')
                             + ('<p class="meta">' + _h(e['meta']) + '</p>' if e['meta'] else '') + '</article>\n')
        parts.append('</section>\n')
    parts.append('<footer>' + _h(doc['footer']) + '</footer>\n</main>\n</body>\n</html>\n')
    return ''.join(parts)


def file_name(name):
    """A file name for the pack, safe on a Mac and on Windows: '<project> hand-over pack'."""
    base = re.sub(r'[\x00-\x1f<>:"/\\|?*]+', ' ', str(name or '')).strip(' .')
    base = ' '.join(base.split())[:80].rstrip(' .') or 'Project'
    return base + ' hand-over pack'


# ---------------------------------------------------------------- the pack
def build(V, L, project_root, *, name=None, sections=None, keep=(), now_ms=None, clock=None, recent_days=RECENT_DAYS):
    """The hand-over pack of one project: its sections (each with a count, picked or not), the privacy check's
    findings, what was left out as internal, and the document (as data, Markdown and HTML) made of the picked
    sections with every finding taken out unless its id is in keep. Read-only. A memory that is not readable here
    is reported by its state alone."""
    data = _panel_data()
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    name = str(name or os.path.basename(os.path.normpath(os.fspath(project_root))) or 'Project')[:120]
    picked = [s for s in SECTION_IDS if sections is None or s in set(sections)]
    keep = {k for k in list(keep or ())[:MAX_KEEP] if isinstance(k, str) and FINDING_ID.fullmatch(k)}
    state, _ = data.where(project_root)
    out = {'state': state, 'name': name, 'made_ms': now_ms, 'file_name': file_name(name)}
    if state not in ('here', 'moved_out'):
        return out
    reader = data._opened(V, L, project_root, clock, out)
    if reader is None:
        return out
    records = reader.part('records', reader.records, [])
    checkpoints, per_app = reader.part('checkpoints', lambda: _checkpoints(reader), ([], {}))
    internal = _Internal(_id_names(records, checkpoints))
    built = _sections(records, checkpoints, per_app, internal.clean, now_ms, recent_days)
    titles = dict(SECTIONS)
    doc = {'project': name, 'made': _day(now_ms), 'sections': []}
    for key in picked:
        section = dict(built[key], id=key, title=titles[key], intro=INTROS[key])
        doc['sections'].append(section)
    findings, removed = _privacy(doc, keep)
    left = internal.references + internal.paths
    footer = 'Made by Project Memory from this project’s memory on this computer. Record IDs, hashes and folder paths are left out.'
    if removed:
        footer += ' ' + ('One thing' if removed == 1 else str(removed) + ' things') + ' that looked private ' + ('was' if removed == 1 else 'were') + ' taken out.'
    doc['footer'] = footer
    out.update(sections=[{'id': key, 'title': titles[key], 'count': built[key]['count'], 'picked': key in picked} for key in SECTION_IDS],
               privacy=findings, removed=removed, left_out={'references': internal.references, 'paths': internal.paths, 'total': left},
               doc=doc, markdown=markdown(doc), html=html_page(doc), problems=reader.problems)
    return out
