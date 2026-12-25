# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.5: Setup's move helper, using the unmodified packaged engine (memory_v67_move).

Project Memory Setup runs it with its private Python, like the activation helper, for Move out,
Make the file again, Undo the move, Move in and Use this copy here, and to read where a project's
memory is. It prints one JSON object: the engine's result, or {"ok": false, "code", "message",
"remedy"} in plain words. A change waits for nothing: when Project Memory helpers of the project
are still running it stops before any change and names them.
"""
from __future__ import annotations
import argparse
import importlib.util
import json
import os
from pathlib import Path
import sys

_APP_FOLDER = os.path.dirname(os.path.abspath(__file__))
if _APP_FOLDER not in sys.path:
    sys.path.insert(0, _APP_FOLDER)
from pmsetup.system import SetupError, setup_lock

HOSTS = ('codex', 'claude-code', 'cowork')


def engine_module(package):
    path = package / 'codex-skills-folder/project-memory/scripts/memory_v67_move.py'
    if not path.is_file():
        raise SetupError('MOVE_UNAVAILABLE', 'This Project Memory package cannot move projects.',
                         'Use Project Memory Setup 6.7.5 or newer.')
    spec = importlib.util.spec_from_file_location('pm_setup_move', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def running_helpers(project):
    """Project Memory helpers bound to this project that are still running (the apps themselves are
    not counted: an app open on another project is fine). Observe only: nothing is stopped."""
    from types import SimpleNamespace
    from pmsetup.project_setup import process_blockers, APP_NAMES
    found = process_blockers([SimpleNamespace(path=str(project))], list(HOSTS))
    return [item for item in found if (item.get('name') or '').lower() not in APP_NAMES]


def require_quiet(project):
    live = running_helpers(project)
    if live:
        raise SetupError('PROJECT_IN_USE', 'Project Memory is still running for this project: '
                         + ', '.join(f"{item['name']} (process {item['pid']})" for item in live[:5]) + '.',
                         'Quit Codex and Claude (for Codex, also from the menu bar or tray), then try again. '
                         'Nothing was changed.')


def public(summary):
    return {k: v for k, v in summary.items() if k != 'manifest'}


def run(args, package):
    move = engine_module(package)
    try:
        if args.inspect_project:
            return move.inspect_project(Path(args.inspect_project))
        if args.inspect_file:
            return public(move.inspect_file(Path(args.inspect_file)))
        project = Path(args.move_out or args.undo or args.move_in)
        require_quiet(project)
        if args.move_out:
            # 8.0.0: the project's own copy of its chats goes along unless the person unticked it (--no-chats); when the
            # file is made again, the engine keeps what was chosen at the move.
            return move.move_out(project, Path(args.to), again=args.again, overwrite=args.overwrite, name=args.name,
                                 chats=False if args.no_chats else None)
        if args.undo:
            return move.cancel_move_out(project)
        result = move.move_in(project, None if args.use_copy else Path(args.file),
                              existing='set_aside' if args.set_aside else 'refuse')
        return result
    except move.MoveError as error:
        return error.public()


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument('--inspect-project'); group.add_argument('--inspect-file')
    group.add_argument('--move-out'); group.add_argument('--undo'); group.add_argument('--move-in')
    p.add_argument('--to'); p.add_argument('--again', action='store_true'); p.add_argument('--overwrite', action='store_true')
    p.add_argument('--name'); p.add_argument('--file'); p.add_argument('--use-copy', action='store_true')
    p.add_argument('--set-aside', action='store_true'); p.add_argument('--no-chats', action='store_true')
    args = p.parse_args(argv)
    if args.move_out and not args.to:
        p.error('--move-out needs --to')
    if args.move_in and not (args.file or args.use_copy):
        p.error('--move-in needs --file or --use-copy')
    os.environ['MEMORY_DIRECT_IO'] = '1'
    os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
    release = Path(__file__).resolve().parent.parent
    packages = list((release / 'package').glob('*'))
    try:
        if len(packages) != 1:
            raise SetupError('PACKAGE_MISSING', 'The verified Project Memory package was not found.',
                             'Reopen Project Memory Setup and run Diagnostics.')
        if args.inspect_project or args.inspect_file:
            result = run(args, packages[0])
        else:
            # The same lock the activation helper and Install / update hold: one change at a time.
            with setup_lock(release.parent.parent):
                result = run(args, packages[0])
        print(json.dumps(result if isinstance(result, dict) and 'ok' in result else {'ok': True, **result}))
        return 0 if result.get('ok', True) else 1
    except Exception as error:
        print(json.dumps(failure(error)))
        return 1


def failure(error):
    code, message, remedy = getattr(error, 'code', None), str(error), getattr(error, 'remedy', None)
    if code is None:
        code = 'MOVE_FAILED'
        message = f'Setup hit an unexpected problem while moving this project ({type(error).__name__}: {error}).'
    if not remedy:
        remedy = ('Nothing else was changed. Try again; if the same problem comes back, open Diagnostics and keep '
                  'the report.')
    return {'ok': False, 'code': code, 'message': message, 'remedy': remedy}


if __name__ == '__main__':
    raise SystemExit(main())
