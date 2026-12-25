# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Read-only filesystem admission before opening either SQLite store.

FUSE and shared filesystems are deliberately unsupported for live WAL stores.
This check never creates a directory, opens SQLite, or repairs storage. Windows
continues using its existing local-NTFS, reparse and ownership checks.
"""
from __future__ import annotations

import ctypes
import os
from pathlib import Path
import re
import sys


class StorageAdmissionError(OSError):
    def __init__(self, code, message, filesystem=None):
        super().__init__(message)
        self.code = code
        self.filesystem = filesystem


REMOTE_PREFIXES = ('fuse', 'macfuse', 'osxfuse', 'nfs', 'smb', 'cifs')
REMOTE_TYPES = {'9p', 'virtiofs', 'afpfs', 'webdav', 'davfs', 'ceph',
                'glusterfs', 'afs', 'coda', 'sshfs'}


def admit_type(filesystem):
    if not isinstance(filesystem, str) or not filesystem.strip():
        raise StorageAdmissionError('STORAGE_LOCATION_UNVERIFIED',
                                    'The filesystem type could not be determined.')
    kind = filesystem.lower().strip()
    if kind in REMOTE_TYPES or kind.startswith(REMOTE_PREFIXES):
        raise StorageAdmissionError('STORAGE_REMOTE_UNSUPPORTED',
                                    'Live Project Memory stores require local storage.', kind)
    return kind


def existing_ancestor(path):
    # resolve follows existing symlink components before selecting the mount.
    # The Windows caller validates reparses before resolve through its own API.
    node = Path(path).resolve()
    while not node.exists():
        if node.parent == node:
            raise StorageAdmissionError('STORAGE_LOCATION_UNVERIFIED',
                                        'No existing storage ancestor could be inspected.')
        node = node.parent
    return node


def _unescape_mount(value):
    return re.sub(r'\\([0-7]{3})', lambda m: chr(int(m.group(1), 8)), value)


def linux_filesystem(path, mountinfo):
    """Select the deepest containing mount, including escaped and bind paths."""
    target = Path(path)
    matches = []
    for line in mountinfo.splitlines():
        before, sep, after = line.partition(' - ')
        left, right = before.split(), after.split()
        if not sep or len(left) < 6 or len(right) < 3:
            continue
        mount = Path(_unescape_mount(left[4]))
        if not mount.is_absolute():
            continue
        if target == mount or mount in target.parents:
            matches.append((len(mount.parts), right[0]))
    if not matches:
        raise StorageAdmissionError('STORAGE_LOCATION_UNVERIFIED',
                                    'The storage mount is absent from mountinfo.')
    # Later entries win for an overmounted path of equal depth.
    return max(enumerate(matches), key=lambda item: (item[1][0], item[0]))[1][1]


class _DarwinStatFS64(ctypes.Structure):
    # __DARWIN_STRUCT_STATFS64 in the Apple SDK's sys/mount.h.
    _fields_ = [
        ('bsize', ctypes.c_uint32), ('iosize', ctypes.c_int32),
        ('blocks', ctypes.c_uint64), ('bfree', ctypes.c_uint64),
        ('bavail', ctypes.c_uint64), ('files', ctypes.c_uint64),
        ('ffree', ctypes.c_uint64), ('fsid', ctypes.c_int32 * 2),
        ('owner', ctypes.c_uint32), ('type', ctypes.c_uint32),
        ('flags', ctypes.c_uint32), ('subtype', ctypes.c_uint32),
        ('fstypename', ctypes.c_char * 16),
        ('mntonname', ctypes.c_char * 1024), ('mntfromname', ctypes.c_char * 1024),
        ('flags_ext', ctypes.c_uint32), ('reserved', ctypes.c_uint32 * 7),
    ]


def darwin_filesystem(path):
    library = ctypes.CDLL(None, use_errno=True)
    function = library.statfs64
    function.argtypes = [ctypes.c_char_p, ctypes.POINTER(_DarwinStatFS64)]
    function.restype = ctypes.c_int
    info = _DarwinStatFS64()
    if function(os.fsencode(path), ctypes.byref(info)) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))
    return info.fstypename.decode('ascii', errors='strict')


def assert_local_storage(paths, *, windows_validator=None):
    """Inspect fresh filesystem observations; return metadata, never authority."""
    observed = []
    try:
        if os.name == 'nt':
            if windows_validator is None:
                raise StorageAdmissionError('STORAGE_LOCATION_UNVERIFIED',
                                            'The native Windows storage validator is required.')
            for path in paths:
                windows_validator(path)
            return [{'filesystem': 'ntfs', 'source': 'existing_windows_validator'}]
        mountinfo = None
        if sys.platform.startswith('linux'):
            with open('/proc/self/mountinfo', encoding='utf-8') as stream:
                mountinfo = stream.read(4 * 1024 * 1024 + 1)
            if len(mountinfo) > 4 * 1024 * 1024:
                raise StorageAdmissionError('STORAGE_LOCATION_UNVERIFIED',
                                            'Mount inventory exceeds the inspection limit.')
        for path in paths:
            node = existing_ancestor(path)
            if sys.platform == 'darwin':
                filesystem = darwin_filesystem(node)
                source = 'statfs64'
            elif mountinfo is not None:
                filesystem = linux_filesystem(node, mountinfo)
                source = 'proc_mountinfo'
            else:
                raise StorageAdmissionError('STORAGE_LOCATION_UNVERIFIED',
                                            'This platform has no supported storage inspector.')
            observed.append({'filesystem': admit_type(filesystem), 'source': source})
        return observed
    except StorageAdmissionError:
        raise
    except (OSError, ValueError, UnicodeError, AttributeError) as error:
        raise StorageAdmissionError('STORAGE_LOCATION_UNVERIFIED',
                                    'Unable to verify local storage: ' + type(error).__name__) from error
