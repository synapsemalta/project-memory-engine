# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: the control panel's search, by meaning, in every project Setup set up.

The person types one question in the panel; the page asks each project in turn (two at a time) and shows the answers
project by project as they come. Each search runs as the search connector's do: in its own short-lived process,
from a verified copy of that project's own engine, read-only (discover and search_memory only, checked again in the
worker), outside the panel's own engine lock, so the panel never waits on it. Never a private project. The person's
own searches are not AI reads, so nothing is written to the projects' read logs.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import sys
import uuid

HERE = Path(__file__).resolve().parent
COWORK = HERE.parent / 'cowork-server'
for folder in (str(COWORK), str(HERE)):
    if folder not in sys.path:
        sys.path.insert(0, folder)

import project_memory_search_server as search  # noqa: E402
from project_memory_search_roots import PANEL_APP, PanelRegistry  # noqa: E402

SESSION = 'panel-' + uuid.uuid4().hex     # this panel's searches, told apart in the engine (nothing is kept)


class PanelDispatcher(search.ReadOnlyDispatcher):
    def __init__(self, registry_file, *, interpreter=None):
        super().__init__(registry_file, app=PANEL_APP, interpreter=interpreter)
        self.registry = PanelRegistry(registry_file)

    def note_read(self, root, operation, request, result):
        return                              # the person's own search, not an AI read

    def worker_fields(self):
        return {'app': PANEL_APP}


async def _one(registry_file, project_root, query, max_bytes, interpreter):
    router = PanelDispatcher(registry_file, interpreter=interpreter)
    request = search.search_request(PANEL_APP, SESSION, query, 'auto', max_bytes)
    return await router.call(str(project_root), 'search_memory', request)


def search_project(registry_file, project_root, query, *, max_bytes=search.DEFAULT_BYTES, interpreter=None):
    """One project's answer to the person's question, or a plain refusal. Never raises for a bad request."""
    try:
        return asyncio.run(_one(Path(registry_file), project_root, query, max_bytes, interpreter or sys.executable))
    except ValueError as error:
        return {'ok': False, 'read_only': True, 'error': {'code': 'REQUEST_INVALID', 'message': str(error)}}


if __name__ == '__main__':      # not a program of its own
    raise SystemExit(os.EX_USAGE if hasattr(os, 'EX_USAGE') else 64)
