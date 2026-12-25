# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.3.0: the family search, read-only, for one project's chats.

Started for one call by that project's own Project Memory connection (the engine's project_memory_server.py: its
tools memory_family, memory_family_search and memory_project_search) with Project Memory's private Python:

    python -I -B project_memory_family.py      one JSON request on stdin, one JSON reply on stdout

The project's own connection never opens another memory (7.2.1's fence stays). This reads, in a worker of its own per
project from a verified copy of that project's own engine, exactly as search for other apps does (shared transport),
and only what the asking project may read: its family (read-only, both ways, nearest first; 7.8.0: a family made by
folders or by links made by hand on the control panel, each row saying linked_by_hand), and the separate
projects the person allowed for it (once or always) in Project Memory Setup or the control panel. A read outside
that is refused and kept as an ask the person sees in both. Every read goes in the read project's read log (7.2.1,
G), naming the project that read it. Nothing is saved or changed in any memory; a once allowance is used up.

Request: {"format": 1, "reader": <the asking project's folder>, "operation": "family" | "family_search" |
"project_search", "query", "also" (8.3.0: the question in up to two more wordings), "intent", "max_bytes", "project"
(project_search: a name or folder), "chat" (the chat's host_session_key: only a digest is kept)}.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
COWORK = HERE.parent / 'cowork-server'
APPLICATION = HERE.parent
for folder in (str(COWORK), str(HERE)):
    if folder not in sys.path:
        sys.path.insert(0, folder)

from project_memory_cowork_dispatch import record_read  # noqa: E402
from project_memory_cowork_protocol import canonical  # noqa: E402
from project_memory_cowork_roots import RootDenied, safe_path  # noqa: E402
from project_memory_cowork_server import default_registry  # noqa: E402
from project_memory_search_roots import FAMILY_APP, READABLE, FamilyRegistry, families_module  # noqa: E402
import project_memory_search_server as search  # noqa: E402

MAX_REQUEST = 64 * 1024
MAX_FAMILY = 8                      # projects searched in one family search, nearest first
OPERATIONS = ('family', 'family_search', 'project_search')

MESSAGES = {
    'OWN_PROJECT': "That is this chat's own project. Search it with memory_search_saved.",
    'NOT_A_PROJECT': ('No project of that name or folder is set up with Project Memory on this computer. memory_family '
                      'lists this project\'s family and the other projects it may ask about.'),
    'ROOT_PRIVATE': 'That project is private in Project Memory Setup: no other project reads its memory.',
    'FAMILY_UNAVAILABLE': 'Project Memory Setup\'s list of projects cannot be read right now, so no other project is read.',
    'READER_NOT_SET_UP': 'This folder is not a project set up with Project Memory Setup, so it reads no other project.',
}


def refusal(code, message=None, **extra):
    return {'ok': False, 'status': 'not_read', 'read_only': True, 'commit_state': 'not_committed',
            'error': {'code': code, 'message': message or MESSAGES.get(code) or search.MESSAGES.get(code) or
                      ('The read did not run (' + str(code) + '). Nothing was saved or changed.')}, **extra}


class FamilyDispatcher(search.ReadOnlyDispatcher):
    """Search for other apps' read-only dispatcher, on the projects the asking project may read."""

    def __init__(self, registry_file, reader, *, interpreter=None):
        super().__init__(registry_file, app=FAMILY_APP, interpreter=interpreter)
        self.reader = FAMILY_APP
        self.asking = reader
        self.registry = FamilyRegistry(registry_file, reader=reader)

    def note_read(self, root, operation, request, result):
        if operation == 'discover':
            return
        try:
            chat = request.get('host_session_key') if type(request) is dict else None
            ok = type(result) is dict and result.get('ok') is True
            code = (result.get('error') or {}).get('code') if type(result) is dict and type(result.get('error')) is dict else None
            record_read(self.registry.path.parent, root, FAMILY_APP, chat, operation, ok, source=self.asking,
                        code=None if ok else code)
        except Exception:  # noqa: BLE001 - a log never stops a call
            pass

    def worker_fields(self):
        """The worker is told which project reads, so it checks that project's rules again before anything runs."""
        return {'app': FAMILY_APP, 'reader': self.asking}


def own_registry(here=None):
    """Setup's state file beside the release this helper is installed in (<data>/releases/<version>/app/search-server),
    as hook.py finds it. The connection starts this helper from Setup's own state file (the account's home folder,
    never $HOME); $HOME is the launching app's to set, so a state file found through it could name allowances the
    person never made, or none at all. Outside an installed release (a source tree, tests): Setup's usual place."""
    here = Path(here or __file__).resolve()
    release = here.parent.parent.parent
    if here.parent.name == 'search-server' and here.parent.parent.name == 'app' and release.parent.name == 'releases':
        return release.parent.parent / 'installation.json'
    return default_registry()


def _named(state, rules, value):
    """The project a chat named, by folder or by name (a name must be unique)."""
    nodes = rules.tree(state)
    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip()
    try:
        folder = os.path.normcase(str(safe_path(value))) if os.path.isabs(value) else None
    except Exception:  # noqa: BLE001
        folder = None
    if folder:
        return next((name for name in nodes if os.path.normcase(name) == folder), None)
    matches = [name for name, node in nodes.items() if node['name'].casefold() == value.casefold()]
    return matches[0] if len(matches) == 1 else None


def _label(row):
    return f'{row["name"]} ({row["relation"]})' if row.get('relation') and row['relation'] != 'separate' else row['name']


async def _search(router, root, request):
    return await search.search_once(router, root, request)


UNSET_NOTE = (' A folder above this project holds a Project Memory that Setup has not set up (not_set_up): it is not '
              'part of this family until the person sets it up in Project Memory Setup.')


def unset_parents(reader, nodes, *, limit=8):
    """7.6.0: folders above this project that hold a memory Setup has not set up. A family is made of
    set-up projects only, so a chat searched its family and found nothing without being told why."""
    known = {os.path.normcase(name) for name in nodes}
    out = []
    for parent in list(Path(reader).parents)[:limit]:
        try:
            if (parent / 'project_memory').is_dir() and os.path.normcase(str(parent)) not in known:
                out.append({'name': parent.name or str(parent), 'folder': str(parent)})
        except OSError:
            continue
    return out


async def run(request, *, registry_file=None, interpreter=None):
    if type(request) is not dict or request.get('format') != 1 or request.get('operation') not in OPERATIONS:
        return refusal('REQUEST_INVALID', 'The family request was not complete.')
    registry_file = Path(registry_file) if registry_file else own_registry()
    rules = families_module()
    try:
        reader = str(safe_path(request.get('reader')))
        router = FamilyDispatcher(registry_file, reader, interpreter=interpreter)
        state = router.registry.read_all()[0]          # the whole registry: the rules see private projects too
    except RootDenied as error:
        return refusal(error.code)
    except Exception:  # noqa: BLE001
        return refusal('FAMILY_UNAVAILABLE')
    nodes = rules.tree(state)
    me = next((name for name in nodes if os.path.normcase(name) == os.path.normcase(reader)), None)
    if me is None:
        return refusal('READER_NOT_SET_UP')
    members = rules.family(state, me)
    unset = unset_parents(me, nodes)
    operation = request['operation']
    if operation == 'family':
        allowed = [row for row in rules.readable(state, me) if row['how'] in ('always', 'once')]
        others = sorted(node['name'] for name, node in nodes.items()
                        if name != me and not node['private'] and all(name != r['project'] for r in members + allowed))
        return {'ok': True, 'read_only': True, 'project': nodes[me]['name'], 'line': rules.place_line(state, me),
                # 7.8.0: linked_by_hand: the way to that project crosses a link made by hand on the control panel
                'family': [{'name': r['name'], 'relation': r['relation'], 'folder': r['project'],
                            'linked_by_hand': r.get('linked_by_hand') is True} for r in members],
                'allowed': [{'name': r['name'], 'how': r['how'], 'folder': r['project']} for r in allowed],
                'other_projects': others[:40], 'not_set_up': unset,
                'note': ('Search this project first (memory_search_saved), then its family (memory_family_search). '
                         'Another project is read only with the person\'s OK: memory_project_search asks.')
                        + (UNSET_NOTE if unset else '')}
    chat = request.get('chat') if isinstance(request.get('chat'), str) else None
    try:
        base = search.search_request(FAMILY_APP, (chat or 'family')[-64:], request.get('query'),
                                     request.get('intent', 'auto'), request.get('max_bytes', search.DEFAULT_BYTES),
                                     request.get('also'))
    except ValueError as error:
        return refusal('REQUEST_INVALID', str(error))
    if chat:
        base['host_session_key'] = chat[:256]
    if operation == 'family_search':
        if not members:
            return {'ok': True, 'read_only': True, 'project': nodes[me]['name'], 'results': [], 'not_set_up': unset,
                    'note': rules.place_line(state, me) + ' It has no family to read.' + (UNSET_NOTE if unset else '')}
        chosen = members[:MAX_FAMILY]
        share = max(search.MIN_BYTES, base['budget']['max_bytes'] // len(chosen))
        results = []
        for row in chosen:
            reply = await _search(router, row['project'], dict(base, budget={'max_bytes': share}))
            results.append({'from': _label(row), 'project': row['name'], 'relation': row['relation'],
                            'folder': row['project'], 'linked_by_hand': row.get('linked_by_hand') is True,
                            'result': reply})
        return {'ok': True, 'read_only': True, 'project': nodes[me]['name'], 'results': results,
                'more': max(0, len(members) - len(chosen)), 'not_set_up': unset,
                'note': 'Each result names the project it came from. Say so when you use one.' + (UNSET_NOTE if unset else '')}
    target = _named(state, rules, request.get('project'))
    if target is None:
        return refusal('NOT_A_PROJECT')
    how = rules.decision(state, me, target)
    if how == 'self':
        return refusal('OWN_PROJECT')
    if how == 'private':
        try:
            # 7.5.0 (W23): the refusal is logged in the private project's read log, with its reason
            record_read(Path(registry_file).parent, target, FAMILY_APP, chat, 'family_search', False, source=me,
                        code='ROOT_PRIVATE')
        except Exception:  # noqa: BLE001 - a log never stops a call
            pass
        return refusal('ROOT_PRIVATE')
    if how not in READABLE:
        data = Path(registry_file).parent
        try:
            rules.record_ask(data, me, target, chat=chat)
        except OSError:
            pass
        return refusal('ASK_FIRST', (
            f'{nodes[target]["name"]} is a separate project, so {nodes[me]["name"]} reads it only with the person\'s OK. '
            f'Tell them you think the answer may be in {nodes[target]["name"]}, and ask them to allow it in Project Memory '
            'Setup (Families…) or the control panel: once, or always for these two projects. Nothing was read.'),
            asked={'from': nodes[me]['name'], 'to': nodes[target]['name']})
    row = next((r for r in members if r['project'] == target), None) or {'name': nodes[target]['name'], 'relation': 'separate'}
    reply = await _search(router, target, base)
    if how == 'once' and type(reply) is dict and reply.get('ok') is True:
        used_once(Path(registry_file).parent, Path(registry_file), me, target)
    return {'ok': True, 'read_only': True, 'project': nodes[me]['name'], 'from': _label(row), 'how': how,
            'folder': target, 'linked_by_hand': row.get('linked_by_hand') is True, 'result': reply}


def used_once(data, state_file, reader, target):
    """A once allowance is used up, under Setup's own lock (its state file is Setup's)."""
    if str(APPLICATION) not in sys.path:
        sys.path.insert(0, str(APPLICATION))
    try:
        from pmsetup.system import read_json, setup_lock, write_json
        rules = families_module()
        with setup_lock(Path(data)):
            state = read_json(Path(state_file))
            if rules.use_once(state, reader, target):
                write_json(Path(state_file), state)
    except Exception:  # noqa: BLE001 - it lapses within a day anyway
        pass


def main(argv=None):
    os.environ['MEMORY_DIRECT_IO'] = '1'
    os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
    raw = sys.stdin.buffer.read(MAX_REQUEST + 1)
    try:
        if len(raw) > MAX_REQUEST:
            raise ValueError('too large')
        request = json.loads(raw.decode('utf-8'))
    except (ValueError, UnicodeError):
        request = None
    registry = os.environ.get('PROJECT_MEMORY_REGISTRY_FILE') if os.environ.get('PROJECT_MEMORY_TEST_REGISTRY') == '1' else None
    try:
        reply = asyncio.run(run(request, registry_file=registry))
    except Exception:  # noqa: BLE001 - a plain refusal, never a traceback
        reply = refusal('FAMILY_UNAVAILABLE')
    sys.stdout.write(canonical(reply))
    sys.stdout.flush()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
