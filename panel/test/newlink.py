# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Print a fresh one-time link from a running dev panel. usage: newlink.py <work folder>"""
import os
import sys
sys.path.insert(0, os.environ['PM_APP'])
import panel
from pathlib import Path
found = panel.running_panel(Path(sys.argv[1]).resolve() / 'data')
print(found[0] if found else '')
