# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Use repository engines or the exact sealed application's bundled payloads."""
import atexit
from functools import lru_cache
import hashlib
import json
from pathlib import Path, PurePosixPath
import sys
import tempfile
import zipfile

APPLICATION_ROOT = Path(__file__).resolve().parents[1]


@lru_cache(maxsize=2)
def engine_root(platform=None):
    platform = platform or ('windows' if sys.platform == 'win32' else 'mac')
    label = {'mac': 'MAC', 'windows': 'WINDOWS'}[platform]
    repository = APPLICATION_ROOT.parent/platform/(label+'_Project_Memory_6.2.1')
    if repository.is_dir():
        return repository
    release = json.loads((APPLICATION_ROOT/'release.json').read_bytes())
    payload = release['payloads'][platform]
    archive = APPLICATION_ROOT/'payloads'/payload['file']
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == payload['sha256']
    directory = tempfile.TemporaryDirectory(prefix='pm650-application-test-engine-')
    atexit.register(directory.cleanup)
    destination = Path(directory.name).resolve()
    with zipfile.ZipFile(archive) as source:
        for name in source.namelist():
            parts = PurePosixPath(name)
            assert not parts.is_absolute() and '..' not in parts.parts
            assert parts.parts[0] == payload['root']
        source.extractall(destination)
    root = destination/payload['root']
    assert (root/'codex-skills-folder/project-memory/scripts/memory_v62.py').is_file()
    return root
