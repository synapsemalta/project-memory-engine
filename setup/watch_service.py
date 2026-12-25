# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: the background watcher, started at login (pmsetup/background_watch.py has the details).

Runs with the release's private Python: <data>/bin/project-memory-watcher.sh on a Mac, the login item itself on
Windows. It reads codes and times only, never a memory database or chat text, and uses no network.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pmsetup.background_watch import main  # noqa: E402

if __name__ == '__main__':
    sys.exit(main())
