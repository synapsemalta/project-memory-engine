# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Claude status-line wrapper. Installer supplies the project and prior argv file."""
import argparse
import json
from pathlib import Path
from memory_v65_claude_statusline import run_statusline


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project-root',type=Path,required=True)
    parser.add_argument('--previous-argv-file',type=Path)
    args=parser.parse_args();previous=None
    if args.previous_argv_file:
        with args.previous_argv_file.open('rb') as stream:raw=stream.read(32769)
        if len(raw)>32768:raise ValueError('Previous status-line configuration is too large.')
        previous=json.loads(raw.decode('utf-8'))
    return run_statusline(args.project_root,previous_argv=previous)


if __name__=='__main__':raise SystemExit(main())
