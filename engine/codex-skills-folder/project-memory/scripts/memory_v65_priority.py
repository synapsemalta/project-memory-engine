# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.8 (F62): importance cues and the watch's priority checkpoint marker.

People steer a chat, mark something as important, record a decision or call a
milestone exactly when it matters most, so such a message gets its own checkpoint
at once, even straight after another one.

cue() reads a prompt only inside the hook process and returns one closed code (or
None). No phrase, offset, length or hash of the prompt is returned or stored.
mid_turn() is structural: a message that arrives while the chat's previous turn is
still running (a Codex steer keeps the running turn's id; a Claude Code message sent
mid-turn, or a redirect after an interrupted turn, arrives before that turn's Stop).

The marker lives in pm65_watch.state_json next to post_recovery_anchor. The S3
scheduler asks for its checkpoint at the next tool event or at the marked turn's
Stop, and settles it with any verified checkpoint at or after the marked input
revision (so the save includes the marked message).
"""
from __future__ import annotations
import re
import uuid

CUES = ('explicit', 'decision', 'steer', 'milestone', 'mid_turn')
STATES = ('pending', 'requested', 'verified', 'overtaken', 'suppressed')
SCAN_CHARS = 8000
HISTORY = 16
MID_TURN_WINDOW_MS = 15 * 60 * 1000
# 6.6.8 live test G2: while nothing is captured (no active request) the marked message is
# asked for with a capture-first notice at most this often (a tool event, then a Stop).
CAPTURE_NUDGES = 2
# 6.7.1 (B1, live model tests): tool events may use only CAPTURE_NUDGES - 1 of them; the
# last is kept for the turn's Stop. Before, two ignored reminders at tool events used both and
# the Stop never continued the turn, so a marked steer was never saved.
TOOL_NUDGES = CAPTURE_NUDGES - 1
_FENCE = re.compile(r'```.*?(```|$)', re.S)
_QUOTE = re.compile(r'^[ \t]*>.*$', re.M)   # [ \t]: \s would cross lines (slow on long blank runs)
_NEGATED = re.compile(r"\b(not|isn'?t|aren'?t|wasn'?t|never|hardly|un)\s*(that\s+|very\s+|really\s+)?"
                      r"(important|crucial|critical)\b", re.I)
# A sentence is read on its own; questions are never cues ("Have we agreed on the API yet?").
_SENTENCES = re.compile(r'(?<=[.!?])\s+|\n+')
_PATTERNS = (
    ('explicit', re.compile(
        r"\b(this|that)(\s+is|'s)\s+(really\s+|very\s+|super\s+|extremely\s+)?(important|crucial)\b"
        r"|\b(this|that|it)(\s+is|'s)\s+(really\s+|very\s+|super\s+|extremely\s+)?(important|crucial|critical)\s*([.!:]|$)"
        r"|\bimportant\s*[:!]|\b(don'?t|do\s+not)\s+forget\s+(this|that)\b|\bremember\s+this\b"
        r"|\b(remember|keep\s+in\s+mind)\s+that\s*([.!:]|$)|\bkeep\s+(this|that)\s+in\s+mind\b|\bmake\s+a\s+note\s+of\s+(this|that)\b"
        r"|\bfor\s+the\s+record\b|#important\b|\bcheckpoint\s+(this|now)\b|\bsave\s+(your|this|the)\s+progress\b", re.I)),
    ('decision', re.compile(
        r"\b(we|i)(\s+have|'ve)?\s+(decided|agreed|settled\s+on|chosen)\b(?!\s+to\s+(ask|check|wait|see|try|look|test|think)\b)"
        r"|\b(final\s+)?decision\s*[:\-]|\blet'?s\s+go\s+with\b|\bwe('ll|\s+will)\s+go\s+with\b|\bgo\s+with\s+option\b", re.I)),
    ('steer', re.compile(
        r"\b(from\s+now\s+on|from\s+here\s+on|change\s+of\s+plans?)\b|^\s*scratch\s+that\s*[,.;:!]|\bnew\s+plan\s*:", re.I)),
    ('milestone', re.compile(
        r"\bmilestone\s*(:|reached\b|done\b|hit\b|complete\b)|\b(phase|stage|part|step)\s+\w+\s+(is\s+)?(now\s+)?(done|complete|completed|finished)\b"
        r"|\bwe(\s+have|'ve)\s+(just\s+|now\s+)?(shipped|released|launched|deployed)\b|\bwe\s+(just\s+)?shipped\b"
        r"|\b(it|this)(\s+is|'s|\s+has\s+been)\s+(now\s+)?(shipped|released|launched|live|deployed|merged)\b"
        r"|\bthat'?s\s+a\s+wrap\b", re.I)),
)


def cue(prompt):
    """One closed code for an importance cue in the person's own words, else None."""
    if type(prompt) is not str or not prompt:
        return None
    text = _QUOTE.sub(' ', _FENCE.sub(' ', prompt[:SCAN_CHARS * 2]))[:SCAN_CHARS]
    text = _NEGATED.sub(' ', text)
    sentences = [s.strip() for s in _SENTENCES.split(text)]
    sentences = [s for s in sentences if s and not s.endswith('?')]
    for code, pattern in _PATTERNS:
        if any(pattern.search(sentence) for sentence in sentences):
            return code
    return None


def mid_turn(state, *, now_ms, window_ms=MID_TURN_WINDOW_MS, previous_prompt_ms=None):
    """True when a prompt arrives while this chat's previous turn is still running, or after it
    was stopped before it ended: the last scheduler event (no Stop since) was a tool event a
    short while ago, or (6.6.8 live test G1) the chat's previous prompt came after the last
    scheduler event at all, so its turn never ended (a Codex turn stopped during its first tool
    call has no tool event and no Stop). previous_prompt_ms is that prompt's time, read before
    this prompt is stamped; prompts themselves never reach the scheduler."""
    if not isinstance(state, dict):
        return False
    last = state.get('last_hook_ms')
    prompt = previous_prompt_ms
    if (type(prompt) is int and 0 <= now_ms - prompt <= window_ms
            and (type(last) is not int or last < prompt)):
        return True
    if not (type(last) is int and 0 <= now_ms - last <= window_ms):
        return False
    return state.get('last_hook_event') in ('PostToolUse', 'PostToolBatch') and bool(state.get('turn_id'))


def marker_id(watch_key, event_id):
    """The marker of the prompt with this event ID (stable across hook retries)."""
    return 'PRIO-' + str(uuid.uuid5(uuid.NAMESPACE_URL, 'pm668-priority:' + watch_key + ':' + str(event_id)))


def mark(state, *, watch_key, event_id, cue_code, turn_id, input_revision, context_generation,
         now_ms, max_per_hour=6):
    """Record (or keep) the pending marker. Returns the marker; never prompt content."""
    if cue_code not in CUES:
        raise ValueError('Unknown priority cue.')
    history = [t for t in state.get('priority_history', []) if type(t) is int and 0 <= now_ms - t < 3600000][-HISTORY:]
    marker = {'marker_id': marker_id(watch_key, event_id),
              'cue': cue_code, 'turn_id': turn_id if type(turn_id) is str and 0 < len(turn_id) <= 256 else None,
              'input_revision': input_revision, 'context_generation': context_generation, 'marked_ms': now_ms}
    previous = state.get('priority_checkpoint') or {}
    if previous.get('marker_id') == marker['marker_id']:
        return previous  # an exact retry of the same prompt hook
    if previous.get('state') in ('pending', 'requested') and previous.get('context_generation') == context_generation:
        # One open marker at a time: a newer important message moves it forward (the save
        # must then include the newer message too) and is asked for again at once: an open
        # request is delivered again, an exhausted one is overtaken (6.6.8 review: a merged
        # marker that kept 'requested' never asked again). Its own marker_id gives any new
        # request a new identity. It does not count against the hourly cap again.
        marker.update(state='pending', merged=previous.get('merged', 0) + 1)
        state['priority_checkpoint'] = marker
        return marker
    if max_per_hour and len(history) >= max_per_hour:
        marker['state'] = 'suppressed'
    else:
        marker['state'] = 'pending'
        history.append(now_ms)
    state['priority_history'] = history
    state['priority_checkpoint'] = marker
    return marker


def due(state, *, context_generation, asking):
    """The marker the scheduler should act on now, or None."""
    marker = state.get('priority_checkpoint')
    if not marker or marker.get('state') != 'pending' or not asking:
        return None
    if marker.get('context_generation') != context_generation:
        marker.update(state='overtaken', reason='context_generation_changed')
        return None
    return marker


def settle(state, verified, *, now_ms):
    """A verified checkpoint at or after the marked input revision covers the marker."""
    marker = state.get('priority_checkpoint')
    if not marker or marker.get('state') not in ('pending', 'requested') or not verified:
        return False
    revision = verified.get('input_revision')
    if type(revision) is not int or revision < marker['input_revision']:
        return False
    marker.update(state='verified', checkpoint_id=verified.get('checkpoint_id'), verified_ms=now_ms)
    return True
