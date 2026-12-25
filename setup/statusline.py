# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Installer entry point; settings/trust are managed separately."""
from __future__ import annotations
import argparse
from pathlib import Path
import sys
from pmsetup.statusline_dispatch import dispatch


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--data-dir', type=Path)
    parser.add_argument('--previous-argv-file', type=Path)
    parser.add_argument('--previous-argv-sha256')
    args = parser.parse_args()
    data = args.data_dir or Path(__file__).resolve().parents[3]
    try:
        return dispatch(data, argv_path=args.previous_argv_file, argv_sha256=args.previous_argv_sha256,
                        release=Path(__file__).resolve().parents[1])
    except Exception:
        print('Project Memory: status-line configuration is unavailable; review setup.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
