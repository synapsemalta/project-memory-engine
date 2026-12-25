# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.2: the projects Project Memory search (read-only) may read, and its verified engine copies.

The Cowork connector admits only projects set up for Cowork. Search for other apps admits, for each app, only
the projects the person ticked for that app in Project Memory Setup (7.2.1: none until then;
7.2.0 admitted every set-up project), and never a private one. Both are read from the same private registry
(installation.json) on every call: a change in Setup applies to the next call. A standing saving grant never
comes with it. The verified engine copies live in their own private folder (search-runtime).
"""
from __future__ import annotations

import contextlib
import os
from pathlib import Path
import tempfile

from project_memory_cowork_roots import RootDenied, RootRegistry, Snapshot, private_cache

READ_ONLY = frozenset({'discover', 'search_memory'})
RUNTIME = 'search-runtime'
ACCESS_KEY = 'search_access'          # Setup's pmsetup/project_access.py writes it: {app: [project folders]}


def allowed(state, app):
    """The project folders (normcased) Setup allowed `app` to search; none for an unknown or unnamed app."""
    part = state.get(ACCESS_KEY) if type(state) is dict else None
    chosen = part.get(app) if type(part) is dict and isinstance(app, str) else None
    return {os.path.normcase(value) for value in chosen if isinstance(value, str)} if type(chosen) is list else set()


class AnyHostRegistry(RootRegistry):
    """Setup's registry with the projects allowed for this app admitted (whatever their apps) and no grant."""

    def __init__(self, path, release=None, *, app='other'):
        super().__init__(path, release)
        self.app = app

    def not_admitted(self, state, named):
        refusal = super().not_admitted(state, named)
        if refusal.code == 'ROOT_NOT_ACTIVATED' and any(os.path.normcase(name) == named for name in state['projects']):
            return RootDenied('NOT_ALLOWED_FOR_APP', 'Project Memory Setup has not allowed this app to search that project.')
        return refusal

    def admit(self, state):
        state = super().admit(state)                 # private projects are already left out
        chosen = allowed(state, self.app)
        projects = {}
        for name, entry in state['projects'].items():
            if os.path.normcase(name) not in chosen:
                continue
            if type(entry) is dict and type(entry.get('hosts')) is list and entry['hosts']:
                # Admitted like a Cowork project; never with the Cowork saving grant.
                entry = {key: value for key, value in entry.items() if key != 'cowork_grant'}
                entry['hosts'] = list(dict.fromkeys(list(entry['hosts']) + ['cowork']))
            projects[name] = entry
        return dict(state, projects=projects)

    @contextlib.contextmanager
    def snapshot(self, root):
        bundle = self.approved_bundle(root)
        cache = private_cache(self.path.parent / RUNTIME)
        with tempfile.TemporaryDirectory(prefix='engine-', dir=cache) as name:
            scripts = Path(name)
            for filename, body in bundle['files'].items():
                fd = os.open(scripts / filename, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, 'wb') as stream:
                    stream.write(body)
            yield Snapshot(bundle['root'], scripts, bundle['version'], bundle['registry_sha256'], bundle['files_sha256'], self)


FAMILY_APP = 'family'
# 7.6.0: the control panel's own search, for the person at this computer (never an app's connection:
# the search server refuses this name for --app).
PANEL_APP = 'panel'
READABLE = frozenset({'family', 'always', 'once'})


class PanelRegistry(AnyHostRegistry):
    """Every project Setup set up, for the person searching in the control panel: never a private one (left out
    before this), never the Cowork saving grant."""

    def __init__(self, path, release=None):
        super().__init__(path, release, app=PANEL_APP)

    def admit(self, state):
        state = RootRegistry.admit(self, state)
        projects = {}
        for name, entry in state['projects'].items():
            if type(entry) is dict and type(entry.get('hosts')) is list and entry['hosts']:
                entry = {key: value for key, value in entry.items() if key != 'cowork_grant'}
                entry['hosts'] = list(dict.fromkeys(list(entry['hosts']) + ['cowork']))
                projects[name] = entry
        return dict(state, projects=projects)
_FAMILIES = []


def families_module():
    """7.3.0: Setup's family rules (pmsetup/families.py, standard library only), from this app's own copy."""
    if not _FAMILIES:
        import importlib.util
        path = Path(__file__).resolve().parent.parent / 'pmsetup' / 'families.py'
        spec = importlib.util.spec_from_file_location('pm_families', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _FAMILIES.append(module)
    return _FAMILIES[0]


class FamilyRegistry(AnyHostRegistry):
    """7.3.0: the projects one project's chats may read through the family search: its family
    (read-only, both ways; a child switched to separate and a private project left out) and the separate projects the
    person allowed for it, once or always. Never the project itself, never a private one, never a saving grant. The
    rules are decided on the whole registry, before private projects are left out, so a private project in the middle
    of a family never links the projects around it."""

    def __init__(self, path, release=None, *, reader):
        super().__init__(path, release, app=FAMILY_APP)
        self.reader = str(reader)

    def not_admitted(self, state, named):
        refusal = RootRegistry.not_admitted(self, state, named)
        if refusal.code == 'ROOT_NOT_ACTIVATED' and any(os.path.normcase(name) == named for name in state['projects']):
            how = families_module().decision(state, self.reader, named)
            if how == 'self':
                return RootDenied('OWN_PROJECT', 'That is this chat\'s own project: use memory_search_saved.')
            return RootDenied('ASK_FIRST', 'That project is not in this project\'s family and the person has not allowed '
                              'this project to read it.')
        return refusal

    def admit(self, state):
        rules = families_module()
        readable = {os.path.normcase(name) for name in state['projects']
                    if rules.decision(state, self.reader, name) in READABLE}
        state = RootRegistry.admit(self, state)          # private projects are left out
        projects = {}
        for name, entry in state['projects'].items():
            if os.path.normcase(name) not in readable:
                continue
            if type(entry) is dict and type(entry.get('hosts')) is list and entry['hosts']:
                entry = {key: value for key, value in entry.items() if key != 'cowork_grant'}
                entry['hosts'] = list(dict.fromkeys(list(entry['hosts']) + ['cowork']))
            projects[name] = entry
        return dict(state, projects=projects)
