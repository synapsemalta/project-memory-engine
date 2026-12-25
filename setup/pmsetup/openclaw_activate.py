# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.7.0: set a project up for OpenClaw. Run by Setup in the installed release's private Python, as activate.py is:

    <private python> pmsetup/openclaw_activate.py --project <folder> [--settings-home <home>] [--apply --quiesced]

OpenClaw needs nothing of its own inside a project: its plugin and memory connection are installed in OpenClaw
(pmsetup/openclaw_setup.py) and an OpenClaw agent reads the project's AGENTS.md from its workspace. So this is the
same project memory install and upgrade as for the other apps (activate.activate, with the same storage checks,
backups and journals), without any other app's project files (no .codex, .mcp.json or CLAUDE.md), and then the
project is recorded as set up for OpenClaw in Setup's list. Prints one JSON object, as activate.py does.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

# Run as a script from the release's app folder: Setup's package and activate.py sit beside it.
_APP = Path(__file__).resolve().parent.parent
if str(_APP) not in sys.path:
    sys.path.insert(0, str(_APP))

HOST = 'openclaw'


def current(package, project):
    """The project's engine files are this release's and its AGENTS.md has this release's managed block."""
    from pmsetup import ENGINE_VERSION
    from pmsetup.system import digest, read_json
    source = package / 'codex-skills-folder/project-memory'
    memory = project / 'project_memory'
    manifest = read_json(package / 'SOURCE-MANIFEST.json').get('files', {})
    paths = [p for folder in ('scripts', 'references') for p in (source / folder).rglob('*')
             if p.is_file() and p.relative_to(package).as_posix() in manifest]
    paths += [source / name for name in ('BOOT.md', 'SKILL.md', 'RELEASE-SCOPE.json')]
    try:
        if any(not (memory / p.relative_to(source)).is_file() or digest(memory / p.relative_to(source)) != digest(p)
               for p in paths):
            return False
        return '# BEGIN PROJECT MEMORY ' + ENGINE_VERSION in (project / 'AGENTS.md').read_text(encoding='utf-8')
    except (OSError, ValueError):
        return False


def activate(loc, package, project, interpreter, *, apply=False, quiesced=False):
    from pmsetup.system import plain, read_json, write_json
    import activate as activator
    from pmsetup.linked_files import linked_files, refusal
    from pmsetup.search_model import chosen
    from pmsetup.system import SetupError
    project = plain(project)
    linked = linked_files(project)
    if linked:
        message, remedy = refusal(linked)
        raise SetupError('LINKED_FILES', message, remedy)
    if not apply:
        if current(package, project):
            return {'state': 'already_current', 'project': str(project), 'host': HOST}
        result = activator.activate(package, project, interpreter, HOST, apply=False, quiesced=quiesced,
                                    model=chosen(read_json(loc.state_file)), home=loc.home)
        return {**result, 'host': HOST}
    result = activator.activate(package, project, interpreter, HOST, apply=True, quiesced=quiesced,
                                model=chosen(read_json(loc.state_file)), home=loc.home)
    result = {**result, 'person_settings': activator.adopt_settings(loc, package, project)}
    from pmsetup.project_setup import remember_openclaw
    state = read_json(loc.state_file)
    remember_openclaw(state, project)
    write_json(loc.state_file, state)
    return {**result, 'host': HOST,
            'next': 'Start a new chat with an OpenClaw agent whose workspace is this folder. OpenClaw reads its AGENTS.md.'}


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--project', required=True)
    parser.add_argument('--settings-home', type=Path)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--quiesced', action='store_true')
    args = parser.parse_args(argv)
    from pmsetup.system import Locations, SetupError, plain, read_json, setup_lock
    from pmsetup import ENGINE_VERSION
    import activate as activator
    release = _APP.parent
    packages = list((release / 'package').glob('*'))
    try:
        if len(packages) != 1:
            raise SetupError('PACKAGE_MISSING', 'Verified release package not found.',
                             'Reopen Project Memory Setup and run diagnostics.')
        with setup_lock(release.parent.parent):
            loc = Locations.current(data=release.parent.parent)
            if args.settings_home is not None:
                loc.home = plain(args.settings_home)
            from pmsetup.readiness import check_installer_version
            check_installer_version(read_json(loc.state_file), ENGINE_VERSION)
            if args.apply and args.quiesced:
                live = activator.live_memory_helpers(Path(args.project), HOST)
                if live:
                    raise SetupError('CALLERS_ACTIVE', 'Project Memory helpers for this project are still running: '
                                     + ', '.join(f"{item['name']} (process {item['pid']})" for item in live[:5]) + '.',
                                     'Quit the app that started them, then run the setup again. Nothing was changed.')
            result = activate(loc, packages[0], Path(args.project), Path(sys.executable),
                              apply=args.apply, quiesced=args.quiesced)
        print(json.dumps({'ok': True, **result}, indent=2))
        return 0
    except Exception as error:  # noqa: BLE001 - the same plain failure report as activate.py
        print(json.dumps(activator.failure(error), indent=2))
        return 1


if __name__ == '__main__':
    os.environ.setdefault('MEMORY_DIRECT_IO', '1')
    raise SystemExit(main())
