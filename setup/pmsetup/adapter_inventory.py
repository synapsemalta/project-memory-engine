# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Validate a code-only adapter overlay without rewriting the base release pin."""
from .memory_v65_adapter_state import load,verify
from .memory_v65_adapter_bundle import read,strict_json,digest as byte_digest
from .system import plain,digest,SetupError
import re


class InstalledCodeChanged(ValueError):
    pass


class DifferentSetupCopy(ValueError):
    """6.6.8 (F52): the running Setup's own files differ from the ones this release was installed
    from (another copy of the same version). Still a ValueError, so every caller refuses as before."""


def release_marker(path):
    value=strict_json(read(path,8*1024*1024))
    if type(value) is not dict:raise ValueError('The installed release marker must be an object.')
    return value


def expected_bundle(loc):
    from . import APPLICATION_FILES
    expected={p.relative_to(loc.bundle).as_posix():digest(p) for p in (loc.bundle/'pmsetup').glob('*.py')}
    expected.update({name:digest(loc.bundle/name) for name in APPLICATION_FILES})
    return expected


def verify_application(loc,expected=None):
    expected=expected_bundle(loc) if expected is None else expected
    root=plain(loc.release/'app')
    marker=release_marker(loc.release/'installed-bundle.json');baseline=marker.get('application_files')
    if type(baseline) is dict and getattr(loc,'system',None)=='Windows':
        # Releases before 6.6.5 recorded Windows separators ('cowork-server\\x.py') while
        # every caller names these files with '/'. Same files; never two names for one.
        normalized={name.replace('\\','/'):value for name,value in baseline.items()}
        expected={name.replace('\\','/'):value for name,value in expected.items()}
        if len(normalized)!=len(baseline):
            raise ValueError('The installed application inventory names a file twice.')
        baseline=normalized
    if (type(baseline) is not dict
            or any(type(v) is not str or not re.fullmatch('[0-9a-f]{64}',v) for v in baseline.values())):
        raise ValueError('The installed application inventory does not match this release.')
    if set(baseline)!=set(expected):
        raise DifferentSetupCopy('The installed application inventory does not match this release.')
    activation=load(root,'application')
    if activation is not None:
        verify(root,activation)
        overrides=activation['hosts'].get('cowork',{}).get('files',{})
    else:overrides={}
    if not set(overrides)<=set(baseline):raise ValueError('Adapter activation includes an uninstalled source.')
    effective={**baseline,**overrides}
    for name,value in baseline.items():
        if expected[name] not in (value,effective[name]):
            raise DifferentSetupCopy('The supplied application differs outside its recorded adapter repair.')
        if byte_digest(read(plain(root/name),8*1024*1024))!=effective[name]:
            raise InstalledCodeChanged('Installed setup code differs from its base release and adapter activation.')
    return effective


def plugin_source(loc):
    """A repaired application supplies the next plugin export, never imports it."""
    root=plain(loc.release/'app')
    if not (root/'adapter-releases').exists():return loc.bundle
    try:verify_application(loc)
    except (OSError,ValueError) as error:
        raise SetupError('ADAPTER_REPAIR_INCOMPLETE','The installed adapter repair needs verification.',
            'Resume its original operation with callers stopped before exporting a new plugin.') from error
    return root
