# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Fetch the pinned CLI for disposable native hook-approval tests only."""
import json
from pathlib import Path
import platform
import sys
import threading

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from pmsetup.codex_cli import install_private_cli
from pmsetup.system import Locations

base = ROOT/'.native-codex'
home = base/'fixture-home'; home.mkdir(parents=True, exist_ok=True)
loc = Locations(platform.system(), home, base, ROOT)
result = install_private_cli(loc, lambda stage, text, percent: print(text, flush=True) if percent == 100 else None, threading.Event())
relative = Path(result['path']).relative_to(ROOT).as_posix()
(base/'cli-info.json').write_text(json.dumps({**result, 'relative_path':relative}, indent=2)+'\n')
print('Pinned test helper ready:', result['version'], relative)
