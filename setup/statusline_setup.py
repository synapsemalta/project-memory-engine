# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Inspect, then explicitly apply a Claude Code status-line chaining change."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import os
import sys
# 6.6.6 (F22): agents often start Python with -I, which leaves this script's own folder
# off sys.path; Setup's package sits beside it.
_APP_FOLDER = os.path.dirname(os.path.abspath(__file__))
if _APP_FOLDER not in sys.path:
    sys.path.insert(0, _APP_FOLDER)
from pmsetup.ownership import Ownership
from pmsetup import statusline_setup as setup
from pmsetup.settings_fragments import document
from pmsetup.statusline_dispatch import bounded_file, parse
from pmsetup.system import Locations, SetupError, read_json, setup_lock, write_json


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--data-dir', type=Path)
    parser.add_argument('--shell-argv-file', type=Path, help='JSON array ending with the shell command switch, such as ["/bin/zsh","-c"]')
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    loc = Locations.current(data=args.data_dir)
    try:
        shell = parse(bounded_file(args.shell_argv_file, 65536)) if args.shell_argv_file else None
        def run():
            state, _ = document(loc.state_file)
            if 'claude-code' not in state.get('integrations', {}):
                raise SetupError('INTEGRATION_REQUIRED', 'Install the Claude Code integration before configuring its status line.')
            setup.verify_release(loc,state)
            owner = Ownership(loc.data, state)
            proposed = setup.plan(loc, owner, shell_argv=shell)
            if not args.apply:
                return setup.review(proposed)
            result = setup.apply(owner, proposed)
            state['integrations']['claude-code']['status_line'] = result
            write_json(loc.state_file, state)
            return result
        if args.apply:
            with setup_lock(loc.data / 'batch'), setup_lock(loc.data):
                result = run()
        else:
            result = run()
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (OSError, ValueError, SetupError) as error:
        print(json.dumps({'ok': False, 'code': getattr(error, 'code', 'STATUSLINE_CONFIGURATION'),
                          'message': str(error), 'remedy': getattr(error, 'remedy', '')}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
