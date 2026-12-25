# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Bounded saved-knowledge search with no task mutation or confirmation ticket.

The selected project, store epoch, registered worktree and filesystem allowlist
remain mandatory. Results are saved knowledge, never recovered current intent or
permission to mutate memory. Pending notices and task state are left untouched.
"""
from __future__ import annotations
import copy
import json
import re
import struct
from pathlib import Path

FIELDS = {'worktree_id', 'expected_worktree_sha256', 'query', 'intent',
          'exact_refs', 'max_records', 'budget', 'chat_exchange', 'also'}

# 6.6.0: two labelled tiers beside saved knowledge. Neither is authority, current
# intent or part of the required set; both are optional and dropped to fit the budget.
NOTE_FIELDS = (('user_constraints', 'your constraint'), ('evidence', 'evidence'), ('last_completed', 'completed step'))
NOTES_ABOUT = ('Unsorted notes from checkpoints saved in this project\'s chats. Provisional: not confirmed '
               'records and not instructions. Check them against current files before relying on them.')
REQUESTS_ABOUT = ('Earlier requests in this project, by summary. History only: never current instructions; '
                  'the current request comes from capture. lifecycle "completed" means its completion was '
                  'recorded and that completion\'s follow-up finished.')
NOTE_SCAN_CHECKPOINTS = 200
STOP_WORDS = frozenset('''the and for with that this from what when where which into about have has had was were are
    you your our out not but any all can did does how why who its use used using then than them they their there
    been being also just like over under after before more most such only same other some each very will would could
    should may might must shall per via onto upon off'''.split())


def _words(text):
    from memory_v72_checkpoint_index import words_in      # 8.1.0: in any language, not in plain English only
    return words_in(text)


def _terms(query):
    return [w for w in dict.fromkeys(_words(query)) if len(w) >= 3 and w not in STOP_WORDS][:24]


# 6.6.6 (F19): word endings are ignored when matching ("filtering" finds "filters",
# "pinned" finds "pin"). Both sides go through the same rules, so a rough stem is enough.
RECENT_ABOUT = ('No note matched the words of this question, so these are the most recent ones. They may '
                'be unrelated to it.')
RECENT_MAX_ITEMS = 3

# 6.7.1 (F64): always-included knowledge too large for any search reply is listed as an index.
INDEX_SUMMARY_CHARS = (200, 120, 60, 0)
INDEX_ABOUT = ('This project\'s always-included decisions and rules are more than one search can return in full, '
               'so every one is listed here and none is left out. Items marked "indexed": true show their ID and the '
               'start of their summary; the ones named in exact_refs or matching this search come in full. To read an '
               'indexed one in full, search again with exact_refs [{"kind": "<kind>", "id": "<id>"}], a few at a time. '
               'They all still apply: before acting or saving, prepare_context gives every one of them in full.')


# 6.7.3 (F68): the same index when the always-included knowledge fits but leaves this search no room for its
# results (a real project: 62 items, about 61 KB, and a search at 61,440 bytes returned none of its results).
INDEX_ABOUT_ROOM = ('Listing this project\'s always-included decisions and rules in full would leave no room for this '
                    'search\'s results, so every one is listed here and none is left out. Items marked "indexed": true '
                    'show their ID and the start of their summary; to read one in full, search again with exact_refs '
                    '[{"kind": "<kind>", "id": "<id>"}]. They all still apply: before acting or saving, prepare_context '
                    'gives every one of them in full.')


# 6.7.4: the same index instead of refusing a search whose budget cannot hold them in full.
INDEX_ABOUT_BUDGET = ('This project\'s always-included decisions and rules are more than this search\'s budget can '
                      'hold in full, so every one is listed here and none is left out. Items marked "indexed": true '
                      'show their ID and the start of their summary; to read one in full, search again with exact_refs '
                      '[{"kind": "<kind>", "id": "<id>"}], or with a larger budget. They all still apply: before acting '
                      'or saving, prepare_context gives every one of them in full.')
INDEX_ABOUT_PAST = ('This search\'s budget cannot hold even a list of this project\'s always-included decisions and '
                    'rules, so the list of their IDs came anyway (past the budget, see budget_note) and there was no '
                    'room for search results. Search again with a larger budget for summaries and results. They all '
                    'still apply: before acting or saving, prepare_context gives every one of them in full.')
# 7.7.1: every search gives the always-applies decisions and rules in full again, whatever budget was sent, while
# they fit RULES_IN_FULL_MAX bytes. 7.7.0 listed them as one line each in every search, and a chat that sent a small
# budget got only their IDs (7.6 did the same for small budgets): it then wrote without the rules. The budget sent is
# for the optional results, which keep at least RESULTS_FLOOR bytes past the rules. Past RULES_IN_FULL_MAX the rules
# come as the 6.7.1 list, each with the start of its summary.
RULES_IN_FULL_MAX = 131072
RESULTS_FLOOR = 8192
# 8.0.0: a search that sends no budget keeps this much room for its results past the rules and the reply's fixed
# part, so a project with many always-applies rules gets a complete reply too. Measured on a project of 1,800
# checkpoints: 8 saved records, 5 earlier requests, 5 notes and 6 history results needed at most 19,900 bytes with
# the 1,800 kept in reserve. With few rules the reply size is the default itself (SEARCH_BUDGET_FLOOR).
DEFAULT_RESULTS_ROOM = 22528
FULL_ABOUT = ('Every decision and rule that always applies here, in full. They come first in every search and '
              'prepare_context reply: read them before anything else and follow them.')


# 7.7.0: a search's default budget follows the chat's context window: about 1% of it, at about 4 bytes per token,
# never under the floor or over 65,536 bytes. An explicit budget.max_bytes always wins. A chat whose app never
# reported its window keeps the floor (the Claude Code desktop app runs no status line; Cowork reports none).
# 8.0.0: the floor is 28,000 bytes (was 16,000). At 16,000 the checkpoint history, fitted last, was cut in every
# reply of a measured project (2 results shown of 6) and a chat was shown fewer answers than the search had found;
# a complete reply there needs 26,000. The floor is a ceiling for the reply, not a fill: a complete reply stays
# about 19,500 bytes at the median. Nothing else changes: the same tiers, the same counts, the rules in full.
SEARCH_BUDGET_PERCENT = 1
BYTES_PER_TOKEN = 4
SEARCH_BUDGET_FLOOR = 28000
SEARCH_BUDGET_CEILING = 65536


def window_budget(window_tokens):
    """The default search budget, in bytes, for a context window of this many tokens."""
    if type(window_tokens) is not int or window_tokens <= 0:
        return SEARCH_BUDGET_FLOOR
    share = window_tokens * BYTES_PER_TOKEN * SEARCH_BUDGET_PERCENT // 100
    return max(SEARCH_BUDGET_FLOOR, min(SEARCH_BUDGET_CEILING, share))


def reported_window(core, v, host_session_key, agent_id):
    """The context window this chat's app last reported (Claude Code's status line, Codex's model_context_window), or
    None. Read-only: the chat's own watch rows in the continuity store."""
    if not isinstance(host_session_key, str) or not isinstance(agent_id, str):
        return None
    with core.connection(plane='continuity', maintenance=True) as conn:
        if not v.table_exists(conn, 'pm65_watch'):
            return None
        rows = conn.execute('SELECT state_json FROM pm65_watch WHERE host_session_key=? AND agent_id=? '
                            'ORDER BY updated_ms DESC LIMIT 4', (host_session_key, agent_id)).fetchall()
    for row in rows:
        try:
            state = json.loads(row[0])
        except (TypeError, ValueError):
            continue
        if not isinstance(state, dict):
            continue
        sample = state.get('last_sample') if isinstance(state.get('last_sample'), dict) else {}
        baseline = state.get('capacity_baseline') if isinstance(state.get('capacity_baseline'), dict) else {}
        used = sample.get('used_tokens')
        for window in (sample.get('window_tokens'), baseline.get('window_tokens')):
            if type(window) is int and window > 0 and not (type(used) is int and used > window):
                return window
    return None


def budget_choice(core, v, request):
    """7.7.0: the budget this search uses and why ('budget_sent', 'chat_window' or 'window_unknown')."""
    budget = request.get('budget') if isinstance(request.get('budget'), dict) else {}
    if 'max_bytes' in budget:
        return {'max_bytes': budget['max_bytes'], 'basis': 'budget_sent', 'window_tokens': None}
    try:
        window = reported_window(core, v, request.get('host_session_key'), request.get('agent_id'))
    except Exception:  # noqa: BLE001 - an unreadable watch row only means the window is not known
        window = None
    if window is None:
        return {'max_bytes': SEARCH_BUDGET_FLOOR, 'basis': 'window_unknown', 'window_tokens': None}
    return {'max_bytes': window_budget(window), 'basis': 'chat_window', 'window_tokens': window,
            'percent_of_window': SEARCH_BUDGET_PERCENT, 'bytes_per_token': BYTES_PER_TOKEN}


RULES_ROOM_TEXT = (f" A project whose always-applies rules need more gets them in full with {DEFAULT_RESULTS_ROOM:,} "
                   "bytes kept for the results.")


def budget_choice_text(choice):
    """One plain sentence about a chat's default search budget (health_status shows it)."""
    if not isinstance(choice, dict):
        return None
    if choice.get('basis') == 'chat_window':
        return (f"Searches in this chat return up to {choice['max_bytes']:,} bytes unless they send a budget: about "
                f"{SEARCH_BUDGET_PERCENT}% of its {choice['window_tokens']:,}-token context window, at {BYTES_PER_TOKEN} "
                f"bytes per token, kept between {SEARCH_BUDGET_FLOOR:,} and {SEARCH_BUDGET_CEILING:,}." + RULES_ROOM_TEXT)
    return (f"Searches in this chat return up to {SEARCH_BUDGET_FLOOR:,} bytes unless they send a budget: its app has "
            "not reported its context window." + RULES_ROOM_TEXT)


# 7.2 (a probe on a sample project): with twelve always-included rules a 16,000-byte search had no room left for
# history at all, and nothing said so. History now keeps room for its first results while the tiers before it are
# fitted, notes shown only because nothing matched come after it, and a history that cannot fit says so.
HISTORY_SHARE = 2
HISTORY_PER_CHECKPOINT = 2      # memory_v72_checkpoint_index.PER_CHECKPOINT
HISTORY_LEFT_OUT = ('Results from earlier checkpoints matched this search but did not fit this reply (omitted_for_size). '
                    'A larger budget shows them (retry_with, when given).')
# 7.4: with many always-included rules the index filled the reply and history was still left out in
# silence. The index keeps this much room for history's short note when it chooses its summary length (never when it
# is down to IDs only), and _room_for_history_note makes the rest of the room when history matched.
HISTORY_NOTE_ROOM = 640
# 7.8.0: history leaves out the texts this reply already gives as matching unsorted notes, so a text found there
# read as missing from the checkpoint history (a chat could answer "not in the memory bank"). Such a note is now
# marked "also_in_history": true, and history's about says why those texts are not repeated.
HISTORY_SHOWN_ABOUT = (' Texts this reply already gives under provisional_notes (marked "also_in_history": true) are '
                       'left out here, so nothing is shown twice.')


def _same_text(text):
    """A text as the history and notes tiers compare it: case and spacing ignored, its first 400 characters."""
    return ' '.join(str(text or '').casefold().split())[:400]


def also_in_history(notes, history):
    """7.8.0: the matching unsorted notes whose text the history tier found too, marked "also_in_history": true
    (compared as leave_out_shown compares them). Notes shown only because nothing matched are never left out of
    history, so they are not marked. Returns a new tier; the ones given are unchanged."""
    if (not isinstance(notes, dict) or notes.get('matching') != 'keywords' or not isinstance(notes.get('items'), list)
            or not isinstance(history, dict) or not isinstance(history.get('items'), list)):
        return notes
    found = {_same_text(item.get('text')) for item in history['items'] if isinstance(item, dict)}
    items = [dict(item, also_in_history=True) if isinstance(item, dict) and _same_text(item.get('note')) in found
             else item for item in notes['items']]
    return dict(notes, items=items)


def leave_out_shown(history, notes, limit):
    """History without the texts this reply gives as matching unsorted notes (a note trimmed for size stays in
    history), at most HISTORY_PER_CHECKPOINT results from one checkpoint and `limit` in all, best first. 7.8.0: when
    it leaves such a text out, its about says so (HISTORY_SHOWN_ABOUT)."""
    if not isinstance(history, dict) or not isinstance(history.get('items'), list):
        return history
    shown = set()
    if isinstance(notes, dict) and notes.get('matching') == 'keywords':
        shown = {_same_text(item.get('note')) for item in notes.get('items') or [] if isinstance(item, dict)}
    items, taken = [], {}
    for item in history['items']:
        if len(items) >= limit:
            break
        if not isinstance(item, dict) or _same_text(item.get('text')) in shown:
            continue
        if taken.get(item.get('checkpoint_id'), 0) >= HISTORY_PER_CHECKPOINT:
            continue
        taken[item.get('checkpoint_id')] = taken.get(item.get('checkpoint_id'), 0) + 1
        items.append(item)
    out = dict(history, items=items)
    if (shown and isinstance(history.get('about'), str) and not history['about'].endswith(HISTORY_SHOWN_ABOUT)
            and any(isinstance(item, dict) and _same_text(item.get('text')) in shown for item in history['items'])):
        out['about'] = history['about'] + HISTORY_SHOWN_ABOUT
    return out


def index_line(item, chars):
    """One always-included item as an index line: its identity and the start of its summary.

    7.7.0: only what a line needs. kind, id and version are the reference
    exact_refs and expand_records take; authority and status are named only when they are not the usual
    "accepted"; an always-included item is always the current version."""
    content = item.get('content') if isinstance(item.get('content'), dict) else {}
    summary = content.get('summary')
    if not isinstance(summary, str):
        summary = json.dumps(content, sort_keys=True, ensure_ascii=False)
    line = {'kind': item['kind'], 'id': item['id'], 'version': item['version'], 'indexed': True}
    for key in ('authority', 'status'):
        if item.get(key) not in (None, 'accepted'):
            line[key] = item[key]
    if chars:
        line['content'] = {'summary': summary[:chars]}
        if len(summary) > chars:
            line['summary_truncated'] = True
    if item.get('unresolved_conflicts'):
        line['unresolved_conflicts'] = item['unresolved_conflicts']
    return line


def index_view(total, full, chars, full_bytes, missed, about=INDEX_ABOUT, reason=None):
    view = {'mode': 'index', 'items': total, 'in_full': full, 'by_summary': total - full,
            'summary_chars': chars, 'full_bytes': full_bytes, 'about': about}
    if reason:
        view['reason'] = reason
    if missed:
        view['exact_refs_not_in_full'] = missed   # named, but too large for this budget: ask for fewer at a time
    return view


def _stem(word):
    if len(word) <= 3:
        return word
    if word.endswith(('ies', 'ied')) and len(word) > 4:
        return word[:-3] + 'y'
    for suffix in ('ingly', 'edly', 'ings', 'ing', 'ed', 'ly'):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            base = word[:-len(suffix)]
            if len(base) >= 4 and base[-1] == base[-2] and base[-1] not in 'aeiouls':
                base = base[:-1]                      # pinned -> pin, running -> run
            return base[:-1] if base.endswith('e') and len(base) > 3 else base
    if word.endswith(('sses', 'shes', 'ches', 'xes', 'zes')):
        word = word[:-2]
    elif word.endswith('s') and not word.endswith('ss'):
        word = word[:-1]
    return word[:-1] if word.endswith('e') and len(word) > 3 else word


def _score(terms, text):
    lowered = text.lower()
    stems = {_stem(word) for word in _words(lowered)}
    return sum(1 for term in terms if term in lowered or _stem(term) in stems)


# 8.3.0: a question asked in other words as well ("also"). What is found by words alone (checkpoint notes, kept chats) is
# ranked for each wording by itself and the lists are joined (memory_v830_wordings.order); what is also found by meaning
# gets one number over all wordings (memory_v830_ranking).
def _order(control, own, others):
    return control.v.load_module('pm830_wordings', 'memory_v830_wordings.py').order(own, others)


def other_wordings(control):
    """[(text, its vector or None)] of this search's other wordings."""
    vectors = list(getattr(control, 'other_vectors', None) or [])
    texts = list(getattr(control, 'other_wordings', None) or [])
    return [(text, vectors[place] if place < len(vectors) else None) for place, text in enumerate(texts)]


def provisional_notes(control, query, limit):
    """Keyword-matched checkpoint notes (constraints, evidence, completed steps) from
    the whole project, newest first, de-duplicated, sorted ones left out.

    6.6.6 (F19): word endings are ignored, and when nothing matches (a broad question
    such as "what did we do last time?") the most recent notes come back instead,
    labelled matching "recent_unmatched"."""
    c, v = control.c, control.v
    terms = _terms(query)
    if limit <= 0 or not query.strip():
        return None
    asked = [terms] + [_terms(text) for text, _ in other_wordings(control)]
    ranks = [[] for _ in asked]
    from memory_v65_consolidation_items import canonical as item_canonical, digest as item_digest
    from memory_v65_consolidation_config import park_cutoff, _ts_ms
    try:
        cutoff = park_cutoff(control)
    except Exception:
        cutoff = None
    found, seen, scanned, unverified, recent = [], set(), 0, 0, []
    with c.connection(plane='continuity', maintenance=True) as conn:
        c._assert_continuity(conn)
        registered = v.table_exists(conn, 'pm65_consolidation_items')
        rows = conn.execute('SELECT checkpoint_id,payload_json,payload_sha256,created_ts FROM checkpoints '
                            'ORDER BY created_ts DESC,checkpoint_id DESC LIMIT ?', (NOTE_SCAN_CHECKPOINTS,)).fetchall()
        # 8.0.1: a tidy-up anchor carries the newest checkpoint's notes forward as copies. The notes themselves are
        # judged where they were first saved (sorted, saved as a record, or still waiting), never by a copy.
        copies = set()
        if v.table_exists(conn, 'pm65_consolidation_anchor_policy'):
            copies = {found[0] for found in conn.execute(
                "SELECT anchor_id FROM pm65_consolidation_anchor_policy WHERE content_mode='derived_only'")}
        for row in rows:
            c.remaining(); scanned += 1
            if row['checkpoint_id'] in copies:
                continue
            try:
                payload = json.loads(row['payload_json'])
            except ValueError:
                unverified += 1; continue
            if type(payload) is not dict or payload.get('payload_version') != 3 or payload.get('project_id') != control.r['project_id']:
                continue
            if v.digest(payload) != row['payload_sha256'] and item_digest(payload) != row['payload_sha256']:
                unverified += 1; continue
            scope = payload.get('scope') if isinstance(payload.get('scope'), dict) else {}
            born = _ts_ms(row['created_ts'])
            for rank, (field, label) in enumerate(NOTE_FIELDS):
                value = payload.get(field, [])
                for entry in (value if isinstance(value, list) else [value]):
                    if type(entry) is not str or not entry.strip():
                        continue
                    text = entry.strip()
                    key = (field, ' '.join(text.lower().split()))
                    if key in seen:
                        continue           # rows are newest first: the latest copy wins
                    seen.add(key)
                    scores = [_score(words, text) if words else 0 for words in asked]
                    score = max(scores)
                    if not score and (found or len(recent) >= min(limit, RECENT_MAX_ITEMS)):
                        continue
                    origin = item_digest([row['checkpoint_id'], field, entry])
                    state = 'unsorted'
                    if registered:
                        item = conn.execute('SELECT disposition FROM pm65_consolidation_items WHERE origin_key=?', (origin,)).fetchone()
                        if item is not None and item['disposition'] == 'kept_provisional':
                            state = 'kept_provisional'
                        elif item is not None and item['disposition'] != 'undecided':
                            continue       # sorted already: promoted, rejected, superseded or planned
                    if state == 'unsorted' and cutoff is not None and born is not None and born <= cutoff:
                        state = 'parked'
                    item = {'note': text[:600], 'kind': label, 'task_id': scope.get('task_id'),
                            'saved': str(row['created_ts'])[:10], 'state': state, 'truncated': len(text) > 600,
                            'checkpoint_id': row['checkpoint_id'], 'origin_key': origin}
                    if score:
                        for place, its_score in enumerate(scores):
                            if its_score:
                                ranks[place].append(((-its_score, rank, -(born or 0), origin), len(found)))
                        found.append(item)
                    else:
                        recent.append(item)    # newest first; used only when nothing matches
    ordered = [[place for _, place in sorted(ranked)] for ranked in ranks]
    ordered = _order(control, ordered[0], ordered[1:])
    if not found and recent:
        return {'authority': 'provisional', 'about': NOTES_ABOUT, 'matched': 0, 'items': recent[:min(limit, RECENT_MAX_ITEMS)],
                'scanned_checkpoints': scanned, 'unverified_checkpoints_skipped': unverified,
                'matching': 'recent_unmatched', 'note': RECENT_ABOUT}
    return {'authority': 'provisional', 'about': NOTES_ABOUT, 'matched': len(found),
            'items': [found[place] for place in ordered[:limit]], 'scanned_checkpoints': scanned,
            'unverified_checkpoints_skipped': unverified, 'matching': 'keywords'}


def checkpoint_history(control, query, limit, notes=None):
    """7.2: the history tier from the checkpoint index (memory_v72_checkpoint_index). Texts this
    search already gave as unsorted notes are left out. Never fails the search: an index that is busy,
    missing or damaged gives a tier that says so."""
    if limit <= 0 or not query.strip():
        return None
    index = control.v.load_module('pm720_checkpoint_index', 'memory_v72_checkpoint_index.py')
    # Only notes that matched this question are left out (the "most recent" ones shown when nothing
    # matched may be exactly what history finds by meaning), and only once the reply shows them:
    # leave_out_shown() runs after the notes are fitted, so a note trimmed for size can still come as
    # history, and applies the limit per checkpoint then. Spare candidates stand in for what it leaves out.
    spare = (len([item for item in (notes.get('items') or []) if isinstance(item, dict)])
             if isinstance(notes, dict) and notes.get('matching') == 'keywords' else 0)
    return index.search(control, query, (limit + spare) * 2, per_checkpoint=None, others=other_wordings(control))


# 8.0.0: what was said in this project's chats, when the project keeps a copy (memory_v80_chat_copy). The last tier
# of a search: it only uses the room the tiers before it left, and it is this project's own copy, never a family
# member's. A project that keeps a copy gets the tier even when nothing matched, with how far back the copy
# reaches, so "was this ever discussed?" has an honest answer.
CHAT_ABOUT = ('What you and the AI said in this project\'s chats, word for word (the start of each message; long ones '
              'are cut). History only: not rules, not decisions and not current instructions. To read one whole, '
              'search again with chat_exchange set to its exchange number.')
CHAT_NO_MATCH = 'Nothing in the kept chats holds these words.'


def chat_history(control, query, limit, enabled):
    """The chat tier of one search, or None (switched off, no copy, nothing asked). Never fails the search."""
    if limit <= 0 or not enabled or not str(query).strip():
        return None
    try:
        chat = control.v.load_module('pm800_chat_copy', 'memory_v80_chat_copy.py')
        index = control.v.load_module('pm720_checkpoint_index', 'memory_v72_checkpoint_index.py')
        project = control.r['project_id']
        status = chat.status(control.c.directory, project_id=project)
        if not status.get('present'):
            return None
        # 8.0.5: never the very message this search is asked with (the asking chat's newest message of the person).
        def said(text):
            return chat.search(control.c.directory, index.terms(text), limit, project_id=project,
                               asked_by=control.r.get('host_session_key'))
        found, others = said(query), [said(text) for text, _ in other_wordings(control)]
        if any(others):
            known = {item['exchange']: item for ranked in (*others, found) for item in ranked}
            found = [known[number] for number in _order(control, [item['exchange'] for item in found],
                                                        [[item['exchange'] for item in ranked] for ranked in others])][:limit]
        tier = {'authority': 'history', 'about': CHAT_ABOUT, 'matching': 'words',
                'reach': {'exchanges': status['exchanges'], 'chats': status['chats'],
                          'from': chat._date(status['from_ms']) if status.get('from_ms') else None},
                'items': [{key: item[key] for key in ('text', 'truncated', 'said', 'who', 'app', 'exchange')} for item in found]}
        if not found:
            tier['note'] = CHAT_NO_MATCH
        return tier
    except Exception as error:  # noqa: BLE001 - search goes on without the chat copy
        return {'authority': 'history', 'items': [], 'state': 'unavailable',
                'error_code': str(getattr(error, 'code', None) or type(error).__name__)[:40]}


def chat_exchange(control, number, enabled, room):
    """One kept exchange in full, with the one before and after it in the same chat, inside `room` bytes (a text
    that does not fit is cut and says so). None when switched off or not there."""
    if not enabled:
        return {'state': 'switched_off'}
    try:
        chat = control.v.load_module('pm800_chat_copy', 'memory_v80_chat_copy.py')
        rows = chat.read(control.c.directory, number, project_id=control.r['project_id'], around=1)
    except Exception as error:  # noqa: BLE001
        return {'state': 'unavailable', 'error_code': str(getattr(error, 'code', None) or type(error).__name__)[:40]}
    if not rows:
        return {'state': 'not_found', 'exchange': number}
    out = {'authority': 'history', 'state': 'found', 'exchange': number, 'items': rows}
    while len(control.v.canonical(out).encode()) > room and any(len(row['text']) > 200 for row in rows):
        longest = max(rows, key=lambda row: len(row['text']))
        longest['text'] = longest['text'][:max(200, len(longest['text']) * 2 // 3)]
        longest['cut_for_size'] = True
    return out


def closed_label(conn, rid, version):
    """6.6.7 (F25): a request another chat closed for being left (maintenance
    close_abandoned_request) at exactly this saved version."""
    row = conn.execute("SELECT receipt_id, event_json FROM pm_changes WHERE kind='task' AND record_id=? "
                       "AND action='request_closed' AND record_version=? ORDER BY change_id DESC LIMIT 1",
                       (rid, version)).fetchone()
    if row is None:
        return {}
    try:
        reason = json.loads(row[1]).get('reason')
    except (TypeError, ValueError, AttributeError):
        reason = None
    return {'lifecycle': 'closed', 'closed_by_receipt': row[0],
            'closed_reason': reason[:300] if isinstance(reason, str) else None}


def _completion_label(conn, rid, payload):
    """6.6.1: a saved request stays "completion_pending" after request_complete; the
    finished state lives in its completion receipt and follow-up jobs. Report that,
    so history does not show finished work as still open (live test 9)."""
    closed = closed_label(conn, rid, payload.get('version'))
    if closed:
        return closed
    if payload.get('status') != 'completion_pending':
        return {}
    row = conn.execute('SELECT completion_receipt_id FROM pm_request_bindings WHERE request_record_id=? '
                       'AND completion_receipt_id IS NOT NULL AND completion_record_version=? '
                       'ORDER BY binding_revision DESC LIMIT 1', (rid, payload.get('version'))).fetchone()
    if row is None:
        return {}
    states = [r[0] for r in conn.execute('SELECT state FROM pm_jobs WHERE receipt_id=?', (row[0],))]
    done = bool(states) and all(state == 'succeeded' for state in states)
    return {'lifecycle': 'completed' if done else 'completing', 'completion_receipt_id': row[0]}


def past_requests(control, conn, query, limit):
    """Request summaries from the whole project, by keyword and (when the query was
    embedded) by meaning; summaries only, labelled history."""
    c, v = control.c, control.v
    if limit <= 0 or not query.strip():
        return None
    others = other_wordings(control)
    ranking = v.load_module('pm830_ranking', 'memory_v830_ranking.py')
    held = [{rid: share for (kind, rid), share in c._word_shares(conn, text, ranking)[0].items() if kind == 'task'}
            for text in (query, *(text for text, _ in others))]
    wanted, likenesses = {rid for shares in held for rid in shares}, [{} for _ in held]
    semantic = 'not_requested'
    vector = getattr(control, 'query_vector', None)
    if vector is not None:
        semantic = 'available'
        identity = control.query_provider
        vectors = [vector] + [its_vector for _, its_vector in others]
        for row in conn.execute("SELECT DISTINCT h.record_id FROM pm_vectors x JOIN pm_records h ON h.kind=x.kind "
                                "AND h.record_id=x.record_id WHERE x.kind='task' AND h.deleted_at_ms IS NULL"):
            c.remaining()
            head, payload = c._head(conn, 'task', row['record_id'])
            if payload is None or payload.get('authority') != 'user_intent':
                continue
            summary = v.digest(c._embedding_input(payload).encode())
            stored = conn.execute("SELECT * FROM pm_vectors WHERE kind='task' AND record_id=? AND input_sha256=? "
                                  'ORDER BY record_version DESC', (row['record_id'], summary)).fetchall()
            match = next((s for s in stored if s['provider_fingerprint'] == v.digest(dict(identity, dimension=s['dimension']))
                          and s['dimension'] == len(vector)), None)
            if match is None:
                continue
            values = struct.unpack('<%df' % match['dimension'], match['vector'])
            for its_vector, found in zip(vectors, likenesses):
                if its_vector is not None:
                    found[row['record_id']] = c.L._cosine(its_vector, values)
                    if found[row['record_id']] >= c.embedding_config['vector_min_cos']:
                        wanted.add(row['record_id'])
    items = []
    for rid, _ in ranking.ordered([(found or None, ranking.usual(found.values()), shares) for found, shares in zip(likenesses, held)]):
        if rid not in wanted:
            continue
        c.remaining()
        head, payload = c._head(conn, 'task', rid)
        if payload is None or payload.get('authority') != 'user_intent' or head['deleted_at_ms'] is not None:
            continue
        scope = payload.get('scope') if isinstance(payload.get('scope'), dict) else {}
        summary = (payload.get('content') or {}).get('summary')
        item = {'request_id': rid, 'summary': summary[:600] if isinstance(summary, str) else None,
                'lifecycle': payload.get('status'), 'task_id': scope.get('task_id'),
                'saved': str(payload.get('created_at') or '')[:10], 'version': payload.get('version')}
        item.update(_completion_label(conn, rid, payload))
        items.append(item)
        if len(items) >= limit:
            break
    return {'authority': 'history', 'about': REQUESTS_ABOUT, 'items': items, 'semantic_status': semantic}


def control_class(request_module, recovery_module):
    def factory(foundation):
        context_module = foundation.v.load_module('pm62_search_context', 'memory_v62_context.py')
        Context = context_module.control_class(request_module, recovery_module)

        class SearchControl(Context):
            def __init__(self, f):
                super().__init__(f)
                self.search_result = None
                self.budget_choice = None

            def validate(self):
                for key in ('project_id', 'store_epoch', 'host_session_key', 'agent_id', 'worktree_id'):
                    self.f._privacy_identifier(self.r.get(key), key)
                self.f._privacy_path(self.c.db)
                self.need(isinstance(self.r.get('expected_worktree_sha256'), str)
                          and len(self.r['expected_worktree_sha256']) == 64,
                          'SCOPE_MISMATCH', 'Exact discovered worktree fingerprint required.')
                self._text(self.r.get('query'), 'query', 8000)
                wordings = self.v.load_module('pm830_wordings', 'memory_v830_wordings.py')
                try:
                    self.other_wordings = wordings.clean(self.r['query'], self.r.get('also'))
                except wordings.Unusable:
                    self.f.fail('VALIDATION_ERROR', '"also" is a list of up to two more wordings of the question, each a text.',
                                field='also')
                self.need(self.r.get('intent', 'auto') in
                          {'auto', 'exact', 'conceptual', 'history', 'implementation'},
                          'VALIDATION_ERROR', 'Unknown retrieval intent.')
                self.c._refs(self.r.get('exact_refs', []), 50, versions=False)
                self.v.integer(self.r.get('max_records', 24), 0, 50, 'max_records')
                budget = self.r.get('budget', {})
                self.need(type(budget) is dict and not (set(budget) - {'max_bytes'}),
                          'VALIDATION_ERROR', 'Unsupported search response budget.')
                self.limit = budget.get('max_bytes', SEARCH_BUDGET_FLOOR)
                self.v.integer(self.limit, 2048, 65536, 'budget.max_bytes')
                if 'chat_exchange' in self.r:
                    self.v.integer(self.r['chat_exchange'], 1, 2**53, 'chat_exchange')
                self.need(len(self.v.canonical(self.r).encode()) <= 65536,
                          'VALIDATION_ERROR', 'Bounded search request exceeded.')

            def search_scope(self, conn):
                self.f._store_check(conn)
                row = conn.execute('SELECT * FROM pm_worktrees WHERE worktree_id=? AND active=1',
                                   (self.r['worktree_id'],)).fetchone()
                self.need(row is not None and row['project_id'] == self.r['project_id'],
                          'SCOPE_MISMATCH', 'Selected worktree is not registered in this project.')
                tree = dict(row)
                root = Path(tree['canonical_root'])
                self.f._privacy_path(str(root))
                self.need(root.is_dir() and root.resolve() == root
                          and any(root == p or p in root.parents for p in self.c.allowed_roots),
                          'SCOPE_MISMATCH', 'Selected worktree is unavailable or outside allowed roots.')
                self.need(self.c._worktree_fingerprint(tree) == self.r['expected_worktree_sha256'],
                          'REBASE_REQUIRED', 'Worktree observation changed; discover it again.')
                self.c.workspace_root = root
                return self.c._scope({'project_id': self.r['project_id'], 'level': 'worktree',
                    'worktree_id': tree['worktree_id'], 'branch_ref': tree['branch_ref'],
                    'observed_commit': tree['observed_commit']}, self.r['project_id'])

            def invoke(self, response):
                self.validate()
                # 7.7.0: with no budget sent, the chat's own context window sets it (budget_choice).
                self.budget_choice = budget_choice(self.c, self.v, self.r)
                self.limit = self.budget_choice['max_bytes']
                self._configuration(initial=True)
                # Refuse a foreign/moved store before a query reaches even the
                # configured embedding provider. No data is read under old intent.
                with self.c.connection(maintenance=True) as conn:
                    with self.v.read_phase(self.c, conn) as view:
                        scope = self.search_scope(view)
                self._prepare_query()
                with self.c.connection(maintenance=True) as conn:
                    with self.v.read_phase(self.c, conn) as view:
                        fresh_scope = self.search_scope(view)
                        self.need(self._json_equal(scope, fresh_scope), 'REBASE_REQUIRED',
                                  'Worktree scope changed while preparing the query.')
                        self._configuration()
                        knowledge = self._knowledge(view, scope)
                        data = {'read_only': True, 'knowledge_kind': 'saved_knowledge',
                            'scope': scope, 'required': knowledge['items'],
                            'required_set_hash': knowledge['sha'], 'relevant': knowledge['relevant'],
                            'retrieval': {**knowledge['retrieval'], 'no_saved_records': knowledge['no_saved_records'],
                                          **({'wordings': 1 + len(self.other_wordings)} if self.other_wordings else {})},
                            'snapshot_change_id': knowledge['high'],
                            'context_id': None, 'mutation_context_id': None, 'context_prepared': False,
                            'current_input_confirmed': False, 'mutation_ready': False,
                            'recovery_complete': False, 'completion_state': 'not_evaluated',
                            'effect_executed': False, 'external_action_authorized': False,
                            'request_state_checked': False, 'search_budget': copy.deepcopy(self.budget_choice)}
                        tiers = self._tier_policy()
                        self.history_room = (HISTORY_NOTE_ROOM if self.query_route != 'direct'
                                             and tiers['checkpoint_search_enabled'] else 0)
                        self._fit_relevant(response, data)
                        requests = (past_requests(self, view, self.r['query'], tiers['search_past_requests_max_items'])
                                    if self.query_route != 'direct' else None)
                        self._configuration()
                        self.c.remaining()
                notes = (provisional_notes(self, self.r['query'], tiers['search_notes_max_items'])
                         if self.query_route != 'direct' else None)
                # 7.2: every checkpoint, every text field, by words and meaning, labelled history,
                # after the saved knowledge. When room is short, the earlier requests and the matching notes give
                # way first, down to room for history's first HISTORY_SHARE results; notes shown only because
                # nothing matched come after history; a history that cannot fit says so (_fit_history).
                most = tiers['search_history_max_items']
                history = (checkpoint_history(self, self.r['query'], most, notes)
                           if self.query_route != 'direct' and tiers['checkpoint_search_enabled'] else None)
                # 7.8.0: marked before the notes are fitted, so the mark is part of their size.
                notes = also_in_history(notes, history)
                share = self._history_share(response, data, history, most)
                wanted = self._wanted(response, data, requests, notes, history, most)
                unmatched = isinstance(notes, dict) and notes.get('matching') != 'keywords'
                if requests is not None:
                    self._fit(response, data, 'past_requests', requests, keep=share)
                if notes is not None and not unmatched:
                    self._fit(response, data, 'provisional_notes', notes, keep=share)
                if history is not None:
                    history = leave_out_shown(history, data.get('provisional_notes'), most)
                    self._fit_history(response, data, history, wanted)
                    if isinstance(history, dict) and history.get('items') and 'checkpoint_history' not in data:
                        self._room_for_history_note(response, data, history, wanted)
                if notes is not None and unmatched:
                    self._fit(response, data, 'provisional_notes', notes)
                # 8.0.0: the project's own chat copy comes last, in the room that is left.
                if 'chat_exchange' in self.r:
                    whole = chat_exchange(self, self.r['chat_exchange'], tiers['chat_copy_enabled'],
                                          max(1024, self._room() - self._size(response, data)))
                    if self._size(response, dict(data, chat_exchange=whole)) <= self._room():
                        data['chat_exchange'] = whole
                said = (chat_history(self, self.r['query'], tiers['search_chat_max_items'], tiers['chat_copy_enabled'])
                        if self.query_route != 'direct' else None)
                if said is not None:
                    self._fit(response, data, 'chat_history', said)
                self.search_result = data
                return response

            def _size(self, response, data):
                trial = copy.deepcopy(response)
                trial['data'].update(data)
                return len(self.v.canonical(trial).encode()) + 1800

            def _shrink_relevant(self, response, data):
                """Drop the lowest ranked optional results until the reply fits; True when it fits."""
                omitted = 0
                size = self._size(response, data)
                while size > self.limit and data['relevant']:
                    data['relevant'] = data['relevant'][:-1]; omitted += 1
                    size = self._size(response, data)
                if omitted:
                    retrieval = dict(data['retrieval'])
                    retrieval['returned_count'] = len(data['relevant'])
                    retrieval['omitted_optional_count'] = retrieval.get('omitted_optional_count', 0) + omitted
                    retrieval['omitted_for_size'] = omitted
                    data['retrieval'] = retrieval
                    data['relevant_omitted_for_size'] = omitted
                    size = self._size(response, data)
                return size <= self.limit

            def _fit_relevant(self, response, data):
                """6.7.4: a search is no longer refused for size while its must-haves (the always-included
                knowledge) fit. 7.7.1: they come in full whatever budget was sent, while they fit RULES_IN_FULL_MAX
                bytes; the budget sent is for the optional results, which keep at least RESULTS_FLOOR bytes past
                the rules, and data.budget_note says when the reply went past the budget. Past RULES_IN_FULL_MAX
                every rule is listed with the start of its summary (6.7.1), the ones matching the question in full
                as room allows. A guarded recovery read, which may not go past its budget, keeps 6.6.2's sizing.
                prepare_context always gives every rule in full."""
                self.asked_limit = self.limit
                if not data['required']:
                    return self._fit_relevant_at(response, data)
                if not request_module.smart_budget_allowed(self):
                    return self._fit_relevant_at(response, data)
                required = data['required']
                view = {'mode': 'full', 'items': len(required), 'in_full': len(required), 'by_summary': 0,
                        'full_bytes': len(self.v.canonical(required).encode()), 'about': FULL_ABOUT}
                floor = min(self.asked_limit, RESULTS_FLOOR)
                if self._size(response, dict(data, relevant=[], required_view=view)) <= RULES_IN_FULL_MAX:
                    data['required_view'] = view
                    if (self.budget_choice or {}).get('basis') in ('window_unknown', 'chat_window'):
                        # 8.0.0: no budget was sent, so the reply size is the engine's choice: the rules in full
                        # plus DEFAULT_RESULTS_ROOM for every optional tier (saved records, earlier requests,
                        # notes, history), never less than the default. Nothing went past a budget, so no note.
                        rules = self._size(response, dict(data, relevant=[]))
                        self.limit = self.asked_limit = max(self.asked_limit, rules + DEFAULT_RESULTS_ROOM)
                        if isinstance(data.get('search_budget'), dict):
                            data['search_budget'] = dict(data['search_budget'], max_bytes=self.limit,
                                                         room_for_results=DEFAULT_RESULTS_ROOM)
                        self._shrink_relevant(response, data)
                        return
                    if self._size(response, dict(data, relevant=[])) + floor > self.asked_limit:
                        # Measured with the longest note first (a smaller number never lengthens it), then the real one.
                        data['budget_note'] = request_module.smart_budget_note(
                            'search_rules_full', self.asked_limit, RULES_IN_FULL_MAX + RESULTS_FLOOR)
                        limit = max(self.asked_limit, self._size(response, dict(data, relevant=[])) + floor)
                        data['budget_note'] = request_module.smart_budget_note('search_rules_full', self.asked_limit, limit)
                        self.smart_budget = copy.deepcopy(data['budget_note'])
                        self.limit = limit
                    self._shrink_relevant(response, data)
                    return
                # More than RULES_IN_FULL_MAX: the 6.7.1 list with summaries, past a smaller budget.
                if self.asked_limit < SEARCH_BUDGET_CEILING:
                    data['budget_note'] = request_module.smart_budget_note('search_rules_list', self.asked_limit,
                                                                           SEARCH_BUDGET_CEILING)
                    self.smart_budget = copy.deepcopy(data['budget_note'])
                    self.limit = SEARCH_BUDGET_CEILING
                return self._fit_relevant_at(response, data)

            def _fit_relevant_at(self, response, data):
                """6.6.2: optional results shrink to fit, lowest ranked first, and say how many
                were left out. The always-included knowledge is never cut: if it alone does
                not fit, the search is refused with the sizes and the budget that would fit.

                6.7.1 (F64): when no search could hold the always-included knowledge in full (more
                than 65,536 bytes), every item is still listed, by ID and summary, and the ones
                named in exact_refs or matching the question come in full as the budget allows."""
                original, retrieval = list(data['relevant']), copy.deepcopy(data['retrieval'])
                if self._shrink_relevant(response, data):
                    self._room_for_results(response, data, original, retrieval)
                    return
                size = self._size(response, data)
                required = data['required']
                fits_at = -(-size // 1024) * 1024
                details = {'search_budget': True, 'budget_bytes': self.limit, 'needed_bytes': size,
                           'required_items': len(required),
                           'required_bytes': len(self.v.canonical(required).encode()),
                           'max_budget_bytes': 65536}
                if fits_at <= 65536:
                    details['retry_with'] = {'budget': {'max_bytes': fits_at}}
                    message = (f'The always-included project knowledge ({len(required)} items) needs about {size:,} '
                               f'bytes, more than this search\'s {self.limit:,}-byte budget. Nothing was returned. '
                               f'Retry the same search with budget.max_bytes {fits_at}.')
                    self.f.fail('CONTEXT_INCOMPLETE', message, **details)
                self._index_required(response, data, original, retrieval, details)

            def _room_for_results(self, response, data, original, retrieval):
                """6.7.3 (F68): when the always-included knowledge takes most of the budget and pushes
                this search's results out, list it as an index too (nothing left out) if that returns
                more of the results. It still comes in full in prepare_context."""
                if not original or not data.get('relevant_omitted_for_size'):
                    return
                required = data['required']
                required_bytes = len(self.v.canonical(required).encode())
                if required_bytes * 2 <= self.limit:
                    return                                    # the results were crowded out by each other
                details = {'search_budget': True, 'budget_bytes': self.limit, 'needed_bytes': self._size(response, data),
                           'required_items': len(required), 'required_bytes': required_bytes,
                           'max_budget_bytes': 65536}
                trial = copy.deepcopy(data)
                try:
                    self._index_required(response, trial, list(original), copy.deepcopy(retrieval), details)
                except self.v.PMError:
                    return
                trial['required_view'].update(about=INDEX_ABOUT_ROOM, reason='room_for_results')
                if self._size(response, trial) > self.limit and not self._shrink_relevant(response, trial):
                    return
                if len(trial['relevant']) > len(data['relevant']):
                    data.clear(); data.update(trial)

            def _index_required(self, response, data, original, retrieval, details, *, fit_budget=False,
                                about=INDEX_ABOUT, reason=None):
                """6.7.1 (F64): the always-included knowledge as an index: nothing left out.

                6.7.4, fit_budget: the longest summaries that fit this search's budget; when even
                the IDs alone do not, that list comes past the budget (up to 65,536 bytes), with a note."""
                required = data['required']
                total, full_bytes = len(required), details['required_bytes']
                bound = self.limit if fit_budget else 65536
                room = getattr(self, 'history_room', 0)
                past = False

                def sized(chars):
                    lines = [index_line(item, chars) for item in required]
                    trial = dict(data, required=lines, relevant=[], retrieval=retrieval,
                                 required_view=index_view(total, 0, chars, full_bytes, 0, about, reason))
                    trial.pop('relevant_omitted_for_size', None)
                    return lines, trial, self._size(response, trial)

                # 7.4: the longest summaries that leave room for history's note within this search's
                # budget come first; IDs alone never wait for that room.
                for chars in (INDEX_SUMMARY_CHARS[:-1] if room and not fit_budget else ()):
                    lines, trial, needed = sized(chars)
                    if needed + room <= self.limit:
                        break
                else:
                    for chars in INDEX_SUMMARY_CHARS:
                        lines, trial, needed = sized(chars)
                        if needed + (room if chars else 0) <= bound:
                            break
                    else:
                        if fit_budget:
                            # Even the IDs alone are more than the budget: that list comes past it, with nothing
                            # else. Measured with the longest note, then the real one (never longer).
                            about, reason = INDEX_ABOUT_PAST, 'past_budget'
                            trial['required_view'] = index_view(total, 0, chars, full_bytes, 0, about, reason)
                            trial['budget_note'] = request_module.smart_budget_note('search_memory', self.limit, 65536)
                            needed = self._size(response, trial)
                            past = needed <= 65536
                if past:
                    data['budget_note'] = request_module.smart_budget_note('search_memory', self.limit, needed)
                    self.smart_budget = copy.deepcopy(data['budget_note'])
                    self.limit = needed
                elif needed > 65536:
                    message = (f'The always-included project knowledge ({total} items, about {full_bytes:,} bytes) '
                               'is too large for a search even as a list of IDs (more than the 65,536-byte maximum). '
                               'Nothing was returned. Report this: the project\'s always-included knowledge needs '
                               'trimming.')
                    self.f.fail('CONTEXT_INCOMPLETE', message, **dict(details, needed_bytes=needed, index_view=True))
                if needed > self.limit:
                    fits_at = -(-needed // 1024) * 1024
                    details.update(needed_bytes=needed, index_view=True, retry_with={'budget': {'max_bytes': fits_at}})
                    message = (f'The always-included project knowledge ({total} items, about {full_bytes:,} bytes) is '
                               'more than any search can return in full, so a search lists every item by ID and summary '
                               f'instead. That list needs about {needed:,} bytes, more than this search\'s '
                               f'{self.limit:,}-byte budget. Nothing was returned. Retry the same search with '
                               f'budget.max_bytes {fits_at}.')
                    self.f.fail('CONTEXT_INCOMPLETE', message, **details)
                data['required'], data['relevant'] = lines, []
                data['retrieval'] = copy.deepcopy(retrieval)
                data.pop('relevant_omitted_for_size', None)
                full = [False] * total
                wanted = {(ref['kind'], ref['id']) for ref in self.c._refs(self.r.get('exact_refs', []), 50, versions=False)}
                state = {'missed': 0}

                def view():
                    data['required_view'] = index_view(total, sum(full), chars, full_bytes, state['missed'], about, reason)

                def upgrade(i, limit=None):
                    lines[i], full[i] = required[i], True
                    view()
                    if self._size(response, data) <= (self.limit if limit is None else limit):
                        return True
                    lines[i], full[i] = index_line(required[i], chars), False
                    view()
                    return False
                view()
                for i, item in enumerate(required):          # named in exact_refs: in full first
                    if (item['kind'], item['id']) in wanted and not upgrade(i):
                        state['missed'] += 1
                view()
                terms = _terms(self.r.get('query') or '')
                ranked = sorted((-_score(terms, json.dumps(item.get('content'), ensure_ascii=False)), i)
                                for i, item in enumerate(required) if not full[i]) if terms else []
                data['relevant'] = original                  # then the search results, lowest ranked dropped
                self._shrink_relevant(response, data)
                for score, i in ranked:                      # then the rules that match the question
                    if score < 0 and not full[i]:
                        upgrade(i)
                view()

            def _tier_policy(self):
                from memory_v65_config import parse
                values, _ = parse(self.c.L.read_config_block(str(self.c.directory), 'continuity'),
                                  keys=('search_notes_max_items', 'search_past_requests_max_items',
                                        'search_history_max_items', 'checkpoint_search_enabled',
                                        'chat_copy_enabled', 'search_chat_max_items'))
                return values

            def _room(self):
                # 6.7.4: optional tiers only use room within the budget sent, never the smart budget's.
                return min(self.limit, getattr(self, 'asked_limit', self.limit))

            def _fit(self, response, data, name, tier, keep=0):
                """Optional tiers never break the budget: drop their last items to fit, leaving `keep` bytes free
                (7.2: room kept for history's first results)."""
                omitted = 0
                while True:
                    trial = copy.deepcopy(response)
                    trial['data'].update(data, **{name: dict(tier, omitted_for_size=omitted)})
                    if len(self.v.canonical(trial).encode()) + 1800 + keep <= self._room():
                        data[name] = dict(tier, omitted_for_size=omitted)
                        return
                    if not tier['items']:
                        return
                    tier = dict(tier, items=tier['items'][:-1]); omitted += 1

            def _history_share(self, response, data, history, most):
                """Bytes kept for history while the tiers before it are fitted: room for its first HISTORY_SHARE
                results, or else for saying it was left out (_short_history); none when it has no results or the
                reply has no room even for that."""
                if not isinstance(history, dict) or not history.get('items'):
                    return 0
                first = dict(history, items=history['items'][:min(HISTORY_SHARE, most)], omitted_for_size=0)
                trial = copy.deepcopy(response)
                trial['data'].update(data)
                free = self._room() - len(self.v.canonical(trial).encode()) - 1800
                for kept in (first, self._short_history(history, len(history['items']), 65536)):
                    need = len(self.v.canonical({'checkpoint_history': kept}).encode())
                    if need <= free:
                        return need
                return 0

            @staticmethod
            def _short_history(history, omitted, wanted):
                """History left out entirely: what it is and how far it reaches, how many matched, and the budget
                that shows them (when it is within the search maximum); no results and no about text."""
                short = {key: history[key] for key in ('authority', 'state', 'reach', 'matching', 'semantic_status')
                         if key in history}
                short.update(items=[], omitted_for_size=omitted, left_out=HISTORY_LEFT_OUT)
                if wanted <= 65536:
                    short['retry_with'] = {'budget': {'max_bytes': wanted}}
                return short

            def _wanted(self, response, data, requests, notes, history, most):
                """The budget at which nothing in this reply is trimmed: every optional tier in full and the
                always-included rules in full when they came as an index (rounded up to a whole KB)."""
                whole = dict(data)
                for name, tier in (('past_requests', requests), ('provisional_notes', notes)):
                    if tier is not None:
                        whole[name] = dict(tier, omitted_for_size=0)
                if history is not None:
                    whole['checkpoint_history'] = dict(leave_out_shown(history, notes, most), omitted_for_size=0)
                trial = copy.deepcopy(response)
                trial['data'].update(whole)
                wanted = len(self.v.canonical(trial).encode()) + 1800
                view = data.get('required_view')
                if isinstance(view, dict) and view.get('mode') == 'index' and type(view.get('full_bytes')) is int:
                    wanted += max(0, view['full_bytes'] - len(self.v.canonical(data.get('required')).encode()))
                return -(-wanted // 1024) * 1024

            def _fit_history(self, response, data, history, wanted):
                """History fitted after the tiers above. Never silent: when results are left out it gives the
                budget at which nothing is trimmed (retry_with, up to 65,536); when none fit, it says so (left_out)
                and comes without them, and without its about text when that is what fits."""
                self._fit(response, data, 'checkpoint_history', history)
                if not history.get('items'):
                    return
                fitted = data.get('checkpoint_history')
                if fitted is not None and not fitted.get('omitted_for_size'):
                    return
                if fitted is None or not fitted['items']:
                    short = self._short_history(history, len(history['items']), wanted)
                    options = [short] + ([{k: v for k, v in short.items() if k != 'retry_with'}] if 'retry_with' in short else [])
                else:
                    options = ([dict(fitted, retry_with={'budget': {'max_bytes': wanted}})] if wanted <= 65536 else []) + [fitted]
                for shown in options:
                    trial = copy.deepcopy(response)
                    trial['data'].update(data, checkpoint_history=shown)
                    if len(self.v.canonical(trial).encode()) + 1800 <= self._room():
                        data['checkpoint_history'] = shown
                        return

            def _room_for_history_note(self, response, data, history, wanted):
                """7.4: history that matched is never left out in silence. When the reply is full, the
                matching notes and earlier requests give way first, then the lowest ranked results, then the rules
                given in full beyond the index, until history's short note fits (never past the budget sent)."""
                short = self._short_history(history, len(history['items']), wanted)
                options = [short] + ([{k: v for k, v in short.items() if k != 'retry_with'}] if 'retry_with' in short else [])

                def fitted():
                    for shown in options:
                        trial = copy.deepcopy(response)
                        trial['data'].update(data, checkpoint_history=shown)
                        if len(self.v.canonical(trial).encode()) + 1800 <= self._room():
                            return shown
                    return None

                def give_way():
                    for name in ('provisional_notes', 'past_requests'):
                        tier = data.get(name)
                        if isinstance(tier, dict) and tier.get('items'):
                            data[name] = dict(tier, items=tier['items'][:-1],
                                              omitted_for_size=tier.get('omitted_for_size', 0) + 1)
                            return True
                    if data.get('relevant'):
                        data['relevant'] = data['relevant'][:-1]
                        omitted = data.get('relevant_omitted_for_size', 0) + 1
                        data['relevant_omitted_for_size'] = omitted
                        data['retrieval'] = dict(data['retrieval'], returned_count=len(data['relevant']),
                                                 omitted_optional_count=data['retrieval'].get('omitted_optional_count', 0) + 1,
                                                 omitted_for_size=omitted)
                        return True
                    view = data.get('required_view')
                    if isinstance(view, dict) and view.get('mode') == 'index' and view.get('in_full'):
                        full = [i for i, item in enumerate(data['required']) if not item.get('indexed')]
                        if full:
                            i = full[-1]
                            data['required'][i] = index_line(data['required'][i], view.get('summary_chars') or 0)
                            data['required_view'] = dict(view, in_full=view['in_full'] - 1,
                                                         by_summary=view['by_summary'] + 1)
                            return True
                    return False

                shown = fitted()
                while shown is None and give_way():
                    shown = fitted()
                if shown is not None:
                    data['checkpoint_history'] = shown
                    return
                asked = getattr(self, 'asked_limit', self.limit)
                if request_module.smart_budget_allowed(self):
                    # Only the always-included rules are left and they fill the reply: the note comes past the
                    # budget sent, as the rules themselves would (6.7.4), and budget_note gives the budget for both.
                    trial = copy.deepcopy(response)
                    trial['data'].update(data, checkpoint_history=short,
                                         budget_note=request_module.smart_budget_note('search_memory', asked, 65536))
                    needed = len(self.v.canonical(trial).encode()) + 1800
                    if needed <= 65536:
                        data['budget_note'] = request_module.smart_budget_note('search_memory', asked, needed)
                        self.smart_budget = copy.deepcopy(data['budget_note'])
                        self.limit = needed
                        data['checkpoint_history'] = short

            def decorate(self, response, error=None):
                response['data'].update(context_id=None, mutation_context_id=None,
                    context_prepared=False, current_input_confirmed=False, mutation_ready=False,
                    recovery_complete=False, effect_executed=False, external_action_authorized=False)
                if error is None and response.get('ok') and self.search_result is not None:
                    response['data'].update(copy.deepcopy(self.search_result))
                    response['status'] = 'saved_knowledge_search'
                details = (response.get('error') or {}).get('details')
                if isinstance(details, dict) and details.get('search_budget') is True:
                    # A read-only search has no pending notice or operation to inspect.
                    response['error']['retry_action'] = ('repeat_search_with_retry_with_budget'
                                                         if 'retry_with' in details else 'report_oversized_required_knowledge')
                response['same_request_retry_safe'] = True
                return response

        return SearchControl(foundation)
    return factory
