# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Decide whether a registered project's helpers may run from a global entry point.

A project's helper scripts are trusted only when they equal what Setup recorded at
activation, or exactly what this installed release ships (a verified upgrade made
after activation, such as UPGRADE.py from the same release). Anything else is
refused: a helper that changed through a repository pull or an edit never runs.
"""
from __future__ import annotations
from pathlib import Path
import re

from .system import SetupError, digest, plain

NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]*\.py')
MAX_HELPERS = 256


def release_inventory(release):
    """Name -> SHA-256 of this installed release's engine helpers, or {} if unavailable."""
    try:
        packages = [p for p in plain(Path(release) / 'package').iterdir() if p.is_dir()]
        if len(packages) != 1:
            return {}
        source = plain(packages[0] / 'codex-skills-folder/project-memory/scripts')
        found = {}
        for path in sorted(source.glob('*.py')):
            if not NAME.fullmatch(path.name) or path.is_symlink() or not path.is_file():
                return {}
            found[path.name] = digest(path)
            if len(found) > MAX_HELPERS:
                return {}
        return found
    except (OSError, SetupError, ValueError):
        return {}


def _matches(scripts, inventory):
    try:
        for name, expected in inventory.items():
            if not NAME.fullmatch(name) or type(expected) is not str:
                return False
            path = plain(scripts / name)
            if not path.is_file() or digest(path) != expected:
                return False
        return bool(inventory)
    except (OSError, SetupError, ValueError):
        return False


def project_helpers(scripts):
    try:
        return sorted(p.name for p in plain(scripts).glob('*.py'))
    except (OSError, SetupError):
        return None


def verify_helpers(scripts, recorded, release=None):
    """Return 'recorded', 'release' or None (refuse).

    The release route also requires the project to hold exactly the release's helper
    set, so an extra module can never shadow an import of the verified helpers.
    """
    scripts = Path(scripts)
    if isinstance(recorded, dict) and _matches(scripts, recorded):
        return 'recorded'
    if release is not None:
        shipped = release_inventory(release)
        if shipped and project_helpers(scripts) == sorted(shipped) and _matches(scripts, shipped):
            return 'release'
    return None
