# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.2: one read-only search of one project, in its own short-lived process.

Started by project_memory_search_server.py for every call, like the Cowork connector's worker
(cowork-server/project_memory_cowork_worker.py), from the same verified copy of the project's own
engine. It runs only discover and search_memory: any other operation is refused here, whatever the
server sent. No standing grant, current-request observer or background run is ever passed on.
"""
from __future__ import annotations

import contextlib
import importlib.util
import os
from pathlib import Path
import re
import sys

from project_memory_cowork_protocol import MAX_REQUEST_BYTES, canonical, encode_result, failure, validate_call
from project_memory_cowork_roots import RootDenied, Snapshot, parse, safe_path
from project_memory_search_roots import READ_ONLY, AnyHostRegistry, FAMILY_APP, FamilyRegistry, PANEL_APP, PanelRegistry, RUNTIME

WINDOWS_WORKER = os.name == 'nt'
ISOLATED_WORKER = False
APP = re.compile(r'[a-z][a-z0-9-]{0,31}')        # as the server admits it (--app)


class Discard:
    def write(self, value):
        return len(value)

    def flush(self):
        pass

    def isatty(self):
        return False


def execute(envelope):
    request = envelope.get('request') if type(envelope) is dict else None
    started = False
    try:
        # 7.2.1: 'app' (the app asking) is the one field the search server adds; its projects are checked again here.
        fields = {'format', 'registry', 'project_root', 'snapshot', 'version', 'registry_sha256', 'files_sha256',
                  'operation', 'request', 'app'}
        # 7.3.0: the family search also names the project whose chat reads ('reader'); its rules are checked again here.
        family = type(envelope) is dict and envelope.get('app') == FAMILY_APP
        if (type(envelope) is not dict or set(envelope) != (fields | {'reader'} if family else fields)
                or type(envelope['format']) is not int or envelope['format'] != 1):
            raise ValueError('Invalid private worker envelope.')
        if type(envelope['app']) is not str or APP.fullmatch(envelope['app']) is None:
            raise ValueError('Invalid private worker envelope.')
        if family and (type(envelope['reader']) is not str or not envelope['reader']):
            raise ValueError('Invalid private worker envelope.')
        if envelope['operation'] not in READ_ONLY:
            raise RootDenied('READ_ONLY', 'This connector only searches: it never saves or changes anything.')
        validate_call(envelope['operation'], request)
        registry = (FamilyRegistry(envelope['registry'], reader=str(safe_path(envelope['reader']))) if family
                    else PanelRegistry(envelope['registry']) if envelope['app'] == PANEL_APP     # 7.6.0
                    else AnyHostRegistry(envelope['registry'], app=envelope['app']))
        snapshot_path = safe_path(envelope['snapshot'])
        if snapshot_path.parent != safe_path(registry.path.parent / RUNTIME) or not snapshot_path.name.startswith('engine-'):
            raise RootDenied('SNAPSHOT_LOCATION', 'The worker snapshot is outside its private runtime directory.')
        snapshot = Snapshot(safe_path(envelope['project_root']), snapshot_path, envelope['version'],
                            envelope['registry_sha256'], envelope['files_sha256'], registry)
        snapshot.revalidate()
        if WINDOWS_WORKER:
            if not ISOLATED_WORKER:
                raise RootDenied('WORKER_CONTAINMENT_UNAVAILABLE', 'Windows containment requires the isolated worker entry point.')
            from project_memory_cowork_job import contain_current_process, JobUnavailable
            try:
                contain_current_process()
            except (JobUnavailable, OSError):
                raise RootDenied('WORKER_CONTAINMENT_UNAVAILABLE', 'The isolated Windows worker could not contain its child processes.')
        # One project and one call per process: no module cache carries another project's engine.
        here = {str(Path(__file__).resolve().parent)}
        sys.path[:] = [str(snapshot.scripts)] + [p for p in sys.path if p not in here]
        os.environ['MEMORY_DIRECT_IO'] = '1'
        os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
        sys.dont_write_bytecode = True
        started = True
        with contextlib.redirect_stdout(Discard()), contextlib.redirect_stderr(Discard()):
            spec = importlib.util.spec_from_file_location('pm_search_project_engine', snapshot.scripts / 'memory_db.py')
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
            result = module.execute_v61(str(snapshot.root / 'project_memory/memory.sqlite'), envelope['operation'], request,
                                        direct_io=True, allowed_roots=[str(snapshot.root)], adapter_capabilities={})
        return encode_result(result, request)
    except Exception as error:  # noqa: BLE001 - a closed code back to the server, never a traceback
        code = error.code if isinstance(error, RootDenied) else ('WORKER_FAILED' if started else 'REQUEST_INVALID')
        return canonical(failure(code, request, unknown=False)).encode()


def main():
    global ISOLATED_WORKER
    ISOLATED_WORKER = True
    raw = sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1)
    if len(raw) > MAX_REQUEST_BYTES:
        result = canonical(failure('REQUEST_TOO_LARGE')).encode()
    else:
        try:
            envelope = parse(raw)
        except Exception:  # noqa: BLE001
            envelope = None
        result = execute(envelope)
    sys.stdout.buffer.write(result)
    sys.stdout.buffer.flush()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
