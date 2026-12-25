# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Exact component reuse; previous success is evidence only for unchanged bytes."""
import hashlib
import json
import platform
import re
from pathlib import Path
from .system import SetupError, digest, plain, read_json


def version_tuple(value):
    if not isinstance(value,str) or not re.fullmatch(r'\d+\.\d+\.\d+',value):
        raise SetupError('VERSION_UNRECOGNIZED','The installed version needs review before an update.')
    return tuple(map(int,value.split('.')))


def check_installer_version(state, target):
    installed=state.get('product_version')
    if installed and version_tuple(installed)>version_tuple(target):
        raise SetupError('DOWNGRADE_REFUSED',f'Project Memory {installed} is already installed.',
                         'Use that version or a newer setup app. An older installer cannot change this installation.')


# 7.8.0: the quick install check's fixed count (core_acceptance.QUICK_EXPECTED; a test keeps the two the same).
QUICK_ACCEPTANCE_METHODS = 22


def acceptance_identity(loc, manifest, *, quick=False):
    """What a passed check is evidence for: the exact payload, runner, private runtime and platform, and how many
    tests it ran. 7.8.0: the quick check (Setup's install check) is marked so, with its own count; a full check's
    identity is unchanged. A pass is reused only for the identical identity."""
    runtime=plain(loc.release/'python')
    rows=[]
    for path in sorted(runtime.rglob('*')):
        # Bytecode caches are generated from the verified source/runtime files.
        if path.is_file() and '__pycache__' not in path.parts and path.suffix not in {'.pyc','.pyo'}:
            rows.append((path.relative_to(runtime).as_posix(),digest(path)))
    if not rows:raise SetupError('RUNTIME_MISSING','The private runtime has no verifiable files.')
    identity={'payload_sha256':manifest['payloads'][loc.platform_key]['sha256'],
              'runner_sha256':digest(loc.release/'app/core_acceptance.py'),
              'runtime_sha256':hashlib.sha256(json.dumps(rows,separators=(',',':')).encode()).hexdigest(),
              'platform':platform.platform(),'expected_methods':manifest.get('engine_acceptance_methods',107)}
    if quick:
        identity.update(mode='quick',expected_methods=QUICK_ACCEPTANCE_METHODS)
    return identity


def acceptance_reusable(loc, previous, identity):
    if not previous or previous.get('identity')!=identity or not previous.get('successful'):
        return False
    try:
        path=plain(Path(previous['report']))
        if loc.data/'diagnostics' not in path.parents:return False
        if digest(path)!=previous.get('report_sha256'):return False
        report=read_json(path)
        return (report.get('successful') is True and report.get('methods')==identity['expected_methods']
                and all(report.get(k)==0 for k in ('failure_reports','error_reports','skipped')))
    except (KeyError,OSError,SetupError):
        return False
