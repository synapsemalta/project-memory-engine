# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.3.0: families of projects, found from their folders, and which project may read which.

- A project set up here whose folder is inside another set-up project's folder is its child: the nearest enclosing
  project is the parent. No question is asked; the folders say it.
- 7.8.0: a project that no other project's folder holds may be linked under a parent by hand, on its page in the
  control panel (a "link", kept in Setup's private state as {child folder: parent folder}). Folders win: a link is on
  hold (kept and shown, not counted) while its project sits inside another project's folder, or while the chosen
  parent sits below this project in the family; it counts again when that ends, and unlinking removes it for good. One
  link per project, no loops, both projects set up here, never a private project. A family made by hand follows the
  same rules as one made by folders: reading goes both ways, read-only, nearest first; saving never crosses. Linking
  is a decision to share, so it clears a "separate" switch left on the child. Links are made only by the person, on
  the control panel, and go only when the person unlinks them or a project leaves Setup's list: nothing a project
  folder holds (a record of a move, a copy of a project) ever makes, moves or widens one.
- Other memories inside a project's folder (a folder holding project_memory/) are either copies (a backup,
  rehearsal or upgrade-audit folder, or a memory whose own record names another folder: it was copied) or memories
  Setup does not know: "not set up", shown with their last use. A copy is never family and never searched.
- Inside a family, reading goes both ways (the family search, read-only, own project first, then nearest family) and
  saving never crosses. A child switched to separate, or a private project (7.2.1), never shares.
- Outside the family a project asks first: reading another project needs the person's OK in Setup or the control
  panel, once (the next search within a day) or always for that pair (full autonomy for that pair: off until chosen,
  undone with one click). The family search records each ask, so the person sees what was asked.

Everything is kept in Setup's private state file (never in a project folder, which an AI can edit) and the asks in
Setup's data folder; the family search reads both again on every call. Not a lock: an app running as the person can
open the files themselves. This decides what Project Memory's own connections hand out, so AIs do not mix projects
by default. Standard library only: the family search (search-server/project_memory_family.py) loads it too.
"""
from __future__ import annotations

from collections import deque
import hashlib
import json
import os
from pathlib import Path
import re
import time
import uuid

FAMILY_KEY = 'families'
SEPARATE = 'separate'          # project folders switched to separate: no family sharing
ALWAYS = 'always'              # '<reader>\n<target>': {'granted_ms'}: that pair may read without asking
ONCE = 'once'                  # '<reader>\n<target>': {'granted_ms', 'expires_ms'}: the next search, within a day
PRIVATE = 'private'            # 7.2.1's per-project flag
LINKS = 'links'                # 7.8.0: {child folder: parent folder}, both through _key: a parent chosen by hand
FOLDER, HAND, ON_HOLD, NONE = 'folder', 'hand', 'hand_on_hold', 'none'   # how a project's parent is known
INSIDE, BELOW = 'inside', 'below'   # why a link is on hold: its project is inside a folder, or its parent is below it
ASKS = 'read-asks.json'        # in Setup's data folder: what a project asked to read, newest first
ONCE_MS = 24 * 3600 * 1000
MAX_ASKS = 50
ASK_REPEAT_MS = 10 * 60 * 1000
SCAN_DEPTH = 6
SCAN_ENTRIES = 20000
SKIP = frozenset({'node_modules', '.git', '.hg', '.svn', '__pycache__', '.venv', 'venv', '.tox', '.mypy_cache',
                  '.pytest_cache', '.cache', 'Library', '.Trash', 'project_memory', '$RECYCLE.BIN', 'System Volume Information'})
COPY_WORDS = frozenset({'backup', 'backups', 'rehearsal', 'rehearsals'})
RELATIONS = {(1, 0): 'parent', (2, 0): 'grandparent', (0, 1): 'child', (0, 2): 'grandchild', (1, 1): 'sibling'}


def _key(path):
    return os.path.normcase(os.path.abspath(str(path)))


def _name(state, key):
    entry = (state.get('projects') or {}).get(key)
    name = entry.get('name') if isinstance(entry, dict) else None
    return name if isinstance(name, str) and name.strip() else (re.split(r'[\\/]', key.rstrip('\\/'))[-1] or key)


def _registered(state):
    """{normcased folder: folder as recorded} for every project set up here."""
    projects = state.get('projects') if isinstance(state, dict) else None
    return {_key(name): name for name, entry in (projects or {}).items() if isinstance(name, str) and isinstance(entry, dict)}


def _private(state, name):
    entry = (state.get('projects') or {}).get(name)
    return isinstance(entry, dict) and entry.get(PRIVATE) is True


def settings(state):
    part = state.get(FAMILY_KEY) if isinstance(state, dict) else None
    part = part if isinstance(part, dict) else {}
    return {SEPARATE: [k for k in part.get(SEPARATE, []) if isinstance(k, str)] if isinstance(part.get(SEPARATE), list) else [],
            ALWAYS: {k: v for k, v in (part.get(ALWAYS) or {}).items() if isinstance(k, str) and isinstance(v, dict)}
            if isinstance(part.get(ALWAYS), dict) else {},
            ONCE: {k: v for k, v in (part.get(ONCE) or {}).items() if isinstance(k, str) and isinstance(v, dict)}
            if isinstance(part.get(ONCE), dict) else {},
            LINKS: {k: v for k, v in (part.get(LINKS) or {}).items() if isinstance(k, str) and isinstance(v, str)}
            if isinstance(part.get(LINKS), dict) else {}}


def _folder_parents(registered):
    """{key: the key of the nearest set-up project whose folder holds it, or None}."""
    out = {}
    for key in registered:
        parents = [k for k in registered if k != key and key.startswith(k.rstrip(os.sep) + os.sep)]
        out[key] = max(parents, key=len) if parents else None
    return out


def _reaches(parents, start, target):
    """True when walking up from `start` (itself included) reaches `target`."""
    seen = set()
    while start is not None and start not in seen:
        if start == target:
            return True
        seen.add(start)
        start = parents.get(start)
    return False


def _links(state, registered):
    """The stored links between projects set up here, judged: (folder parents, the links that count {child key:
    parent key}, the links on hold {child key: (parent key, why)}).

    A link counts when its project has no folder parent and it closes no loop. It is on hold, kept and shown but not
    counted, while its project sits inside another project's folder (INSIDE: folders win) or while the chosen parent
    sits below this project in the family, through folders, other links or both (BELOW: it would close a loop). A
    link on hold counts again when that ends. Links are taken in a fixed order, each checked against the folders and
    the links taken before it, so the result never depends on the file's order, and every stored link between two
    projects set up here is one or the other: none is left out of sight."""
    folder = _folder_parents(registered)
    parents = dict(folder)
    counted, held = {}, {}
    for child, chosen in sorted((_key(c), _key(p)) for c, p in settings(state)[LINKS].items()):
        if child not in registered or chosen not in registered or child == chosen or child in counted or child in held:
            continue
        if folder[child] is not None:
            held[child] = (chosen, INSIDE)
        elif _reaches(parents, chosen, child):
            held[child] = (chosen, BELOW)
        else:
            parents[child] = chosen
            counted[child] = chosen
    return folder, counted, held


def tree(state):
    """Every project set up here: {folder: {'name', 'parent', 'children', 'private', 'separate', 'linked_by_hand',
    'link_state', 'hand_parent', 'link_hold'}}, folders as recorded. The parent is the nearest set-up project whose
    folder holds this one; a project no folder holds may have a parent linked by hand (7.8.0). link_state says how
    the parent is known: 'folder', 'hand', 'hand_on_hold' (this project has a link made by hand that is on hold; the
    folder parent, if any, is the parent meanwhile) or 'none'. hand_parent is the folder its link made by hand names
    (counting or on hold), else None. link_hold says why a link is on hold: 'inside' (this project sits inside
    another project's folder) or 'below' (the chosen parent sits below this project in the family), else None."""
    registered = _registered(state)
    separate = {_key(k) for k in settings(state)[SEPARATE]}
    folder, counted, held = _links(state, registered)
    nodes = {}
    for key, name in registered.items():
        parent = folder[key] if folder[key] is not None else counted.get(key)
        hand, why = held[key] if key in held else (counted.get(key), None)
        state_of = (ON_HOLD if key in held else HAND if key in counted else FOLDER if folder[key] is not None
                    else NONE)
        nodes[name] = {'name': _name(state, name), 'parent': registered[parent] if parent is not None else None,
                       'children': [], 'private': _private(state, name), 'separate': key in separate,
                       'linked_by_hand': key in counted, 'link_state': state_of,
                       'hand_parent': registered[hand] if hand is not None else None, 'link_hold': why}
    for name, node in nodes.items():
        if node['parent'] is not None:
            nodes[node['parent']]['children'].append(name)
    for node in nodes.values():
        node['children'].sort(key=lambda child: (nodes[child]['name'].casefold(), child))
    return nodes


def _shares(nodes, name):
    return name in nodes and not nodes[name]['private']


def _linked(nodes, child):
    """True when a child and its parent share: neither private, and the child not switched to separate."""
    node = nodes.get(child)
    return bool(node and node['parent'] is not None and not node['separate']
                and _shares(nodes, child) and _shares(nodes, node['parent']))


def family(state, project, *, nodes=None):
    """The projects `project` reads as family, nearest first: [{'project', 'name', 'relation', 'distance',
    'linked_by_hand'}]. linked_by_hand: the way between the two crosses a link made by hand (7.8.0); a parent linked
    by hand is still 'parent'. Empty for a private project, a project switched to separate with no children, or one
    not set up here."""
    nodes = tree(state) if nodes is None else nodes
    start = next((name for name in nodes if _key(name) == _key(project)), None)
    if start is None or not _shares(nodes, start):
        return []
    seen, by_hand, out, queue = {start: (0, 0)}, {start: False}, [], deque([start])
    while queue:
        here = queue.popleft()
        up, down = seen[here]
        steps = []
        if _linked(nodes, here):
            steps.append((nodes[here]['parent'], (up + 1, down) if down == 0 else (up, down - 1),
                          nodes[here]['linked_by_hand']))
        steps += [(child, (up, down + 1), nodes[child]['linked_by_hand'])
                  for child in nodes[here]['children'] if _linked(nodes, child)]
        for other, where, hand in steps:
            if other not in seen:
                seen[other] = where
                by_hand[other] = by_hand[here] or bool(hand)
                queue.append(other)
                out.append(other)
    def relation(where):
        up, down = where
        return RELATIONS.get(where) or ('ancestor' if down == 0 else 'descendant' if up == 0 else 'relative')
    rows = [{'project': name, 'name': nodes[name]['name'], 'relation': relation(seen[name]),
             'distance': sum(seen[name]), 'linked_by_hand': by_hand[name]} for name in out]
    return sorted(rows, key=lambda row: (row['distance'], row['name'].casefold(), row['project']))


def families(state):
    """Each family (a tree of two or more projects that share): its top project and its members, for the lists."""
    nodes = tree(state)
    out = []
    for name, node in sorted(nodes.items(), key=lambda item: (item[1]['name'].casefold(), item[0])):
        top = name
        while _linked(nodes, top):
            top = nodes[top]['parent']
        if top == name and not _linked(nodes, name) and any(_linked(nodes, child) for child in node['children']):
            out.append({'top': name, 'name': node['name'], 'members': [name] + [r['project'] for r in family(state, name)]})
    return out


def _pair(reader, target):
    return _key(reader) + '\n' + _key(target)


def decision(state, reader, target, *, now_ms=None):
    """May `reader`'s chats read `target`'s memory? One of: 'self', 'family', 'always', 'once', 'ask', 'private',
    'not_set_up'. Read-only: a once allowance is used up by use_once() after the read."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    nodes = tree(state)
    reader_name = next((name for name in nodes if _key(name) == _key(reader)), None)
    target_name = next((name for name in nodes if _key(name) == _key(target)), None)
    if reader_name is None or target_name is None:
        return 'not_set_up'
    if reader_name == target_name:
        return 'self'
    if nodes[target_name]['private']:
        return 'private'
    if any(row['project'] == target_name for row in family(state, reader_name)):
        return 'family'
    part = settings(state)
    if _pair(reader_name, target_name) in part[ALWAYS]:
        return 'always'
    once = part[ONCE].get(_pair(reader_name, target_name))
    if once and type(once.get('expires_ms')) is int and once['expires_ms'] > now_ms:
        return 'once'
    return 'ask'


def readable(state, reader, *, now_ms=None):
    """Every project `reader` may read now, and how: [{'project', 'name', 'how', 'relation'}], family first."""
    rows = [dict(row, how='family') for row in family(state, reader)]
    seen = {row['project'] for row in rows}
    for name, node in sorted(tree(state).items(), key=lambda item: (item[1]['name'].casefold(), item[0])):
        if name in seen or _key(name) == _key(reader):
            continue
        how = decision(state, reader, name, now_ms=now_ms)
        if how in ('always', 'once'):
            rows.append({'project': name, 'name': node['name'], 'how': how, 'relation': 'separate', 'distance': None})
    return rows


# ── the person's choices (Setup and the control panel call these with Setup's lock held) ───────────────

def _part(state):
    part = state.get(FAMILY_KEY)
    if not isinstance(part, dict):
        part = state[FAMILY_KEY] = {}
    return part


def _tidy(state):
    part = state.get(FAMILY_KEY)
    if isinstance(part, dict):
        for name in (SEPARATE, ALWAYS, ONCE, LINKS):
            if not part.get(name):
                part.pop(name, None)
        if not part:
            state.pop(FAMILY_KEY, None)


def set_separate(state, project, separate):
    """Switch a project to separate (no family sharing) or back. Returns True when something changed."""
    registered = _registered(state)
    if _key(project) not in registered:
        raise ValueError('That folder is not a project set up here.')
    name = registered[_key(project)]
    current = settings(state)[SEPARATE]
    has = any(_key(k) == _key(name) for k in current)
    if bool(separate) == has:
        return False
    part = _part(state)
    part[SEPARATE] = sorted([k for k in current if _key(k) != _key(name)] + ([name] if separate else []))
    _tidy(state)
    return True


def allow(state, reader, target, mode, *, now_ms=None):
    """Let `reader`'s chats read `target`: 'once' (the next search, within a day) or 'always' (that pair, until
    undone). A private project cannot be allowed."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    if mode not in (ONCE, ALWAYS):
        raise ValueError('Choose once or always.')
    registered = _registered(state)
    if _key(reader) not in registered or _key(target) not in registered or _key(reader) == _key(target):
        raise ValueError('Both must be different projects set up here.')
    if _private(state, registered[_key(target)]):
        raise ValueError(f'{_name(state, registered[_key(target)])} is private, so no other project reads it.')
    part = _part(state)
    pair = _pair(registered[_key(reader)], registered[_key(target)])
    if mode == ALWAYS:
        part.setdefault(ALWAYS, {})[pair] = {'granted_ms': now_ms}
        part.get(ONCE, {}).pop(pair, None)
    else:
        part.setdefault(ONCE, {})[pair] = {'granted_ms': now_ms, 'expires_ms': now_ms + ONCE_MS}
    _tidy(state)
    return pair


def revoke(state, reader, target):
    """Take back an allowance for that pair (once and always). Returns True when something changed."""
    part = state.get(FAMILY_KEY)
    if not isinstance(part, dict):
        return False
    pair = _pair(reader, target)
    changed = False
    for name in (ALWAYS, ONCE):
        if isinstance(part.get(name), dict) and part[name].pop(pair, None) is not None:
            changed = True
    _tidy(state)
    return changed


def use_once(state, reader, target):
    """A once allowance is used: remove it. Returns True when one was there."""
    part = state.get(FAMILY_KEY)
    if isinstance(part, dict) and isinstance(part.get(ONCE), dict) and part[ONCE].pop(_pair(reader, target), None) is not None:
        _tidy(state)
        return True
    return False


def allowances(state, *, now_ms=None):
    """The pairs allowed outside families: [{'reader', 'target', 'reader_name', 'target_name', 'mode', ...}]."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    registered = _registered(state)
    rows = []
    part = settings(state)
    for mode in (ALWAYS, ONCE):
        for pair, value in part[mode].items():
            reader, _, target = pair.partition('\n')
            if reader not in registered or target not in registered:
                continue
            if mode == ONCE and not (type(value.get('expires_ms')) is int and value['expires_ms'] > now_ms):
                continue
            rows.append({'reader': registered[reader], 'target': registered[target], 'mode': mode,
                         'reader_name': _name(state, registered[reader]), 'target_name': _name(state, registered[target]),
                         **{k: v for k, v in value.items() if k in ('granted_ms', 'expires_ms')}})
    return sorted(rows, key=lambda r: (r['reader_name'].casefold(), r['target_name'].casefold(), r['mode']))


# ── 7.8.0: links made by hand on the control panel (Setup's lock held by the callers that write) ──────────

def _stored_links(state):
    part = state.get(FAMILY_KEY) if isinstance(state, dict) else None
    links = part.get(LINKS) if isinstance(part, dict) else None
    return links if isinstance(links, dict) else None


def hand_link(state, child):
    """The parent folder (as recorded) a link made by hand names for `child`, counting or not, else None."""
    registered = _registered(state)
    for stored_child, parent in settings(state)[LINKS].items():
        if _key(stored_child) == _key(child):
            return registered.get(_key(parent), parent)
    return None


def has_links(state, project):
    """True when a link made by hand is stored for this folder, as child or as parent, counting or on hold."""
    key = _key(project)
    return any(key in (_key(child), _key(parent)) for child, parent in settings(state)[LINKS].items())


def link_token(child, parent):
    """A stable name for the link made by hand `child` under `parent`: the first 32 hex characters of the SHA-256 of
    the two folder keys. The control panel's page gets it instead of the folders, and hands it back to undo that
    link, also when the page has no project of its own for the other end."""
    return hashlib.sha256((_key(child) + '\n' + _key(parent)).encode('utf-8', 'surrogatepass')).hexdigest()[:32]


def link_by_token(state, token):
    """The stored link of that token: (child folder, parent folder), as recorded for projects set up here, else
    None."""
    registered = _registered(state)
    for child, parent in settings(state)[LINKS].items():
        if link_token(child, parent) == token:
            return registered.get(_key(child), child), registered.get(_key(parent), parent)
    return None


def link(state, child, parent):
    """Link `child` under `parent` by hand: the person's decision that the two share. Returns {'changed',
    'separate_cleared', 'removed'}: changed is False when it already was so (nothing is touched then);
    separate_cleared is True when the child had been kept separate (a switch left from an earlier parent, which would
    have left the new link sharing nothing) and shares again now; removed lists a stored link this one replaced, as
    unlink() reports them: the same two the other way round, on hold until now, so no pair is ever stored twice.
    Refused (ValueError, in plain words): the same project twice, a project not set up here, a private project, a
    child that already has a parent or a link (inside another project's folder, which wins, or linked by hand,
    counting or on hold: undo that first), or a loop (a project under its own child or grandchild)."""
    registered = _registered(state)
    if _key(child) not in registered or _key(parent) not in registered:
        raise ValueError('Both must be projects set up on this computer.')
    if _key(child) == _key(parent):
        raise ValueError('A project cannot be its own parent.')
    child_name, parent_name = registered[_key(child)], registered[_key(parent)]
    for name in (child_name, parent_name):
        if _private(state, name):
            raise ValueError(f'{_name(state, name)} is private: it never shares, so it is never linked.')
    nodes = tree(state)
    node = nodes[child_name]
    folder_parent = _folder_parents(registered)[_key(child_name)]
    if folder_parent is not None:
        holder = _name(state, registered[folder_parent])
        raise ValueError(f'{node["name"]} is inside {holder}\'s folder, so {holder} is already its parent. '
                         'A project inside another project\'s folder keeps that parent.')
    if node['hand_parent'] is not None:
        if node['linked_by_hand'] and _key(node['hand_parent']) == _key(parent_name):
            return {'changed': False, 'separate_cleared': False, 'removed': []}
        on_hold = '' if node['linked_by_hand'] else ' (that link is on hold)'
        raise ValueError(f'{node["name"]} is already linked under {nodes[node["hand_parent"]]["name"]}{on_hold}. '
                         'Unlink it first.')
    step, seen = parent_name, set()
    while step is not None and step not in seen:
        if step == child_name:
            raise ValueError(f'{nodes[parent_name]["name"]} is {node["name"]}\'s child or grandchild, so it cannot '
                             'also be its parent.')
        seen.add(step)
        step = nodes[step]['parent']
    # The parent's own link under this child, on hold until now (had it counted, the loop check above refused).
    reverse = (_key(parent_name), _key(child_name))
    removed = _removed(state, nodes, registered, lambda *stored: stored == reverse)
    part = _part(state)
    links = part.get(LINKS) if isinstance(part.get(LINKS), dict) else {}
    links = {k: v for k, v in links.items() if _key(k) != _key(child_name)}
    links[_key(child_name)] = _key(parent_name)
    part[LINKS] = links
    cleared = set_separate(state, child_name, False)       # linking is a decision to share
    _tidy(state)
    return {'changed': True, 'separate_cleared': cleared, 'removed': removed}


def _removed(state, nodes, registered, wanted):
    """Take out the stored links `wanted(child key, parent key)` picks; what went, as unlink() reports it."""
    links = _stored_links(state)
    rows = []
    for child, parent in list((links or {}).items()):
        if not isinstance(child, str) or not isinstance(parent, str) or not wanted(_key(child), _key(parent)):
            continue
        name = registered.get(_key(child))
        node = nodes.get(name) if name is not None else None
        counts = bool(node and node['linked_by_hand'] and _key(node['hand_parent']) == _key(parent))
        rows.append({'child': name or child, 'parent': registered.get(_key(parent), parent),
                     'state': HAND if counts else ON_HOLD})
        links.pop(child)
    return sorted(rows, key=lambda row: (row['state'] != HAND, row['child'], row['parent']))


def unlink(state, one, other):
    """Undo the link made by hand between two projects: every link stored between that pair, either way round,
    counting or on hold, so none stays behind to count later. Returns what was removed, the one that counted first:
    [{'child', 'parent', 'state'}] (folders as recorded; state 'hand' when it counted, else 'hand_on_hold'), empty
    when there was none."""
    pair = {_key(one), _key(other)}
    removed = _removed(state, tree(state), _registered(state), lambda child, parent: {child, parent} == pair)
    _tidy(state)
    return removed


def drop_links(state, projects):
    """A project forgotten or removed from Setup's list: every link it is part of goes. Returns True when one went."""
    links = _stored_links(state)
    if links is None:
        return False
    gone = {_key(p) for p in projects}
    found = [k for k, v in links.items() if _key(k) in gone or _key(v) in gone]
    for stored in found:
        links.pop(stored)
    _tidy(state)
    return bool(found)


def link_choices(state, project, *, nodes=None):
    """What the control panel may offer this project (folders as recorded, by name): {'parents': [...],
    'children': [...]}, the same rules link() keeps. A parent: any other project that is not private and not below
    this one, offered only while this project has no parent and no link of its own (one on hold is undone first). A
    child: any other project that is not private, has no parent and no link of its own, and is not above this one.
    Nothing for a private project or one not set up here."""
    nodes = tree(state) if nodes is None else nodes
    me = next((name for name in nodes if _key(name) == _key(project)), None)
    if me is None or nodes[me]['private']:
        return {'parents': [], 'children': []}

    def below(name, top):
        step, seen = name, set()
        while step is not None and step not in seen:
            if step == top:
                return True
            seen.add(step)
            step = nodes[step]['parent']
        return False

    def free(name):
        return nodes[name]['parent'] is None and nodes[name]['hand_parent'] is None
    order = sorted(nodes, key=lambda name: (nodes[name]['name'].casefold(), name))
    others = [name for name in order if name != me and not nodes[name]['private']]
    parents = [name for name in others if not below(name, me)] if free(me) else []
    children = [name for name in others if free(name) and not below(me, name)]
    return {'parents': parents, 'children': children}


def hand_links(state):
    """Every link made by hand between projects set up here, for the lists: [{'child', 'child_name', 'parent',
    'parent_name', 'state', 'hold', 'holder', 'holder_name', 'token'}]. state is 'hand' (it counts) or 'hand_on_hold';
    hold says why it is on hold ('inside': the child sits inside `holder`'s folder, and that project is its parent
    meanwhile; 'below': the chosen parent sits below the child in the family), else None; token is its link_token."""
    nodes = tree(state)
    rows = []
    for name, node in nodes.items():
        if node['hand_parent'] is None:
            continue
        holder = node['parent'] if node['link_hold'] == INSIDE else None
        rows.append({'child': name, 'child_name': node['name'], 'parent': node['hand_parent'],
                     'parent_name': nodes[node['hand_parent']]['name'], 'state': node['link_state'],
                     'hold': node['link_hold'], 'holder': holder,
                     'holder_name': nodes[holder]['name'] if holder is not None else None,
                     'token': link_token(name, node['hand_parent'])})
    return sorted(rows, key=lambda r: (r['parent_name'].casefold(), r['child_name'].casefold(), r['child']))


# ── asks: written by the family search when it refuses, read by Setup and the control panel ──────────────

def asks_path(data):
    return Path(data) / ASKS


def read_asks(data):
    try:
        raw = json.loads(asks_path(data).read_text(encoding='utf-8'))
        rows = raw.get('asks') if isinstance(raw, dict) else None
    except (OSError, ValueError):
        rows = None
    return [row for row in rows if isinstance(row, dict) and isinstance(row.get('from'), str) and isinstance(row.get('to'), str)
            and type(row.get('at_ms')) is int] if isinstance(rows, list) else []


def _write_asks(data, rows):
    path = asks_path(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name('.' + path.name + '.' + uuid.uuid4().hex)
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as stream:
        stream.write(json.dumps({'format': 1, 'asks': rows[:MAX_ASKS]}, separators=(',', ':')))
    os.replace(temporary, path)


def record_ask(data, reader, target, *, chat=None, now_ms=None):
    """The family search refused a read outside the family: keep the ask (newest first, a repeat within ten
    minutes is the same ask). The chat is kept only as a short digest."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    rows = read_asks(data)
    pair = _pair(reader, target)
    if rows and _pair(rows[0]['from'], rows[0]['to']) == pair and now_ms - rows[0]['at_ms'] < ASK_REPEAT_MS:
        return False
    rows = [r for r in rows if _pair(r['from'], r['to']) != pair]
    digest = hashlib.sha256(chat.encode('utf-8')).hexdigest()[:16] if isinstance(chat, str) and chat else None
    _write_asks(data, [{'from': str(reader), 'to': str(target), 'at_ms': now_ms, 'chat': digest}] + rows)
    return True


def forget_ask(data, reader, target):
    rows = read_asks(data)
    kept = [r for r in rows if _pair(r['from'], r['to']) != _pair(reader, target)]
    if len(kept) != len(rows):
        _write_asks(data, kept)
        return True
    return False


def open_asks(state, data, *, now_ms=None):
    """Asks still waiting for the person (not allowed since, both projects still set up, the target not private)."""
    rows = []
    for ask in read_asks(data):
        how = decision(state, ask['from'], ask['to'], now_ms=now_ms)
        if how == 'ask':
            rows.append({**ask, 'from_name': _name(state, _registered(state)[_key(ask['from'])]),
                         'to_name': _name(state, _registered(state)[_key(ask['to'])])})
    return rows


# ── what else lies inside the projects' folders (Setup's list and the control panel) ─────────────────────

def _copy_folder(parts):
    words = [w for part in parts for w in re.split(r'[^a-z0-9]+', part.lower()) if w]
    return any(w in COPY_WORDS for w in words) or any(a == 'upgrade' and b == 'audit' for a, b in zip(words, words[1:]))


def _last_use(memory):
    times = []
    for name in ('memory.sqlite', 'memory.sqlite-wal', 'memory.db'):
        try:
            times.append(int(os.stat(memory / name).st_mtime * 1000))
        except OSError:
            pass
    return max(times) if times else None


def scan(state, *, locate=None, depth=SCAN_DEPTH, budget=SCAN_ENTRIES):
    """The memories inside the projects' folders that are not projects set up here: [{'path', 'inside', 'kind',
    'last_used_ms'}], kind 'copy' (a backup, rehearsal or upgrade-audit folder, or a copied memory) or 'not_set_up'.
    Folder names and small files only, never a memory store: a folder that holds project_memory/ is not looked
    inside, and the walk is bounded (`budget` folder entries, `depth` levels) so a big project never stalls Setup.
    `locate(memory folder)` may say 'copied' (its own record names another folder: 7.2.1's file_location)."""
    registered = _registered(state)
    found, remaining = [], [budget]

    def walk(top, folder, level, parts):
        if level > depth or remaining[0] <= 0:
            return
        try:
            entries = sorted(os.scandir(folder), key=lambda e: e.name)
        except OSError:
            return
        for entry in entries:
            remaining[0] -= 1
            if remaining[0] <= 0:
                return
            try:
                if not entry.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            name = entry.name
            if name in SKIP or (name.startswith('.') and name != '.project-memory-backups'):
                continue
            path = Path(entry.path)
            if _key(path) in registered:
                continue                      # a project set up here: listed on its own, its inside walked on its own
            if (path / 'project_memory').is_dir():
                memory = path / 'project_memory'
                copied = False
                if locate is not None:
                    try:
                        copied = locate(memory) == 'copied'
                    except (OSError, ValueError):
                        copied = False
                kind = 'copy' if copied or _copy_folder(parts + [name]) else 'not_set_up'
                found.append({'path': str(path), 'inside': registered[_key(top)], 'kind': kind,
                              'last_used_ms': _last_use(memory)})
                continue                      # never inside another memory's folder
            walk(top, path, level + 1, parts + [name])

    for key, name in sorted(registered.items()):
        root = Path(name)
        if root.is_dir():
            walk(key, root, 1, [])
    found.sort(key=lambda row: (row['inside'], row['path']))
    return found


def overview(state, data=None, *, locate=None, now_ms=None, scanned=None):
    """Everything the lists show: each project's place (parent, children, sharing; 7.8.0: how its parent is known,
    its link made by hand with its token and why it is on hold, the children linked under it, counting or on hold,
    and what may be linked), the families, the links made by hand, the other memories (copies and not set up), the
    allowances and the open asks."""
    nodes = tree(state)
    others = scan(state, locate=locate) if scanned is None else scanned
    projects = {}
    on_hold = {}                   # {chosen parent: [children whose link under it is on hold]}
    for name, node in nodes.items():
        if node['link_state'] == ON_HOLD:
            on_hold.setdefault(node['hand_parent'], []).append(name)
    for name, node in nodes.items():
        members = family(state, name, nodes=nodes)
        share = ('private' if node['private'] else 'separate' if node['separate'] and node['parent'] else
                 'family' if members else 'none')
        choices = link_choices(state, name, nodes=nodes)
        projects[name] = {'name': node['name'], 'parent': node['parent'],
                          'parent_name': nodes[node['parent']]['name'] if node['parent'] else None,
                          'children': node['children'], 'sharing': share,
                          'family': members,
                          # 7.8.0: links made by hand
                          'linked_by_hand': node['linked_by_hand'], 'link_state': node['link_state'],
                          'hand_parent': node['hand_parent'],
                          'hand_parent_name': nodes[node['hand_parent']]['name'] if node['hand_parent'] else None,
                          'link_hold': node['link_hold'],
                          'link_token': link_token(name, node['hand_parent']) if node['hand_parent'] else None,
                          'children_linked_by_hand': [c for c in node['children'] if nodes[c]['linked_by_hand']],
                          'children_on_hold': sorted(on_hold.get(name, []),
                                                     key=lambda c: (nodes[c]['name'].casefold(), c)),
                          'parent_choices': choices['parents'], 'child_choices': choices['children'],
                          'copies': [o for o in others if o['inside'] == name and o['kind'] == 'copy'],
                          'not_set_up': [o for o in others if o['inside'] == name and o['kind'] == 'not_set_up']}
    return {'projects': projects, 'families': families(state), 'others': others,
            'links': hand_links(state),
            'allowances': allowances(state, now_ms=now_ms),
            'asks': open_asks(state, data, now_ms=now_ms) if data is not None else []}


def place_line(state, project):
    """One plain line for a chat or a list: which memory this is and where it sits in its family."""
    nodes = tree(state)
    name = next((n for n in nodes if _key(n) == _key(project)), None)
    if name is None:
        return None
    node = nodes[name]
    line = f'Memory: {node["name"]}'
    if node['parent']:
        # 7.8.0: a parent linked by hand holds no folder of this one, so the line says "linked under"
        line += f', {"linked under" if node["linked_by_hand"] else "inside"} {nodes[node["parent"]]["name"]}'
    if node['private']:
        return line + ' (private: it shares with no other project).'
    if node['separate'] and node['parent']:
        return line + ' (separate: it does not share with its family).'
    members = family(state, name)
    if members:
        shown = ', '.join(f'{row["name"]} ({row["relation"]})' for row in members[:4])
        line += f'. Also reads its family, read-only: {shown}' + (' and more' if len(members) > 4 else '')
    return line + '.'
