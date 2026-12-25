# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Exact, restartable file plans for an externally authorized offline upgrade.

The caller verifies its package, owns paired database coordination and persists
the returned record before installation. This module grants no host permissions,
changes no hook registration and never restores a database or runtime directory.
"""
from __future__ import annotations
import hashlib
import os
from pathlib import Path
import re
import stat
import uuid

from memory_v65_preservation import digest
from memory_v65_upgrade_pair import plain

MANAGED = {'AGENTS.md', '.codex/config.toml'}
PROTECTED = ('project_memory/config.yaml', '.codex/hooks.json', '.mcp.json',
             '.claude/settings.json', '.claude/settings.local.json', '.claude/hooks.json', 'CLAUDE.md')


def managed_span(raw):
    """Byte offsets exclude the end marker's line ending; nothing is reencoded."""
    if type(raw) is not bytes:
        raise ValueError('Managed content must be bytes.')
    markers = list(re.finditer(rb'^# (BEGIN|END) PROJECT MEMORY ([0-9]+\.[0-9]+\.[0-9]+)[ \t]*(?=\r?$)', raw, re.M))
    candidates = re.findall(rb'^# (?:BEGIN|END) PROJECT MEMORY[^\r\n]*', raw, re.M)
    if len(candidates) != len(markers) or (markers and len(markers) != 2):
        raise ValueError('Malformed or multiple managed Project Memory blocks.')
    if not markers:
        return None
    first, last = markers
    if first[1] != b'BEGIN' or last[1] != b'END' or first[2] != last[2]:
        raise ValueError('Managed Project Memory block order/version differs.')
    return first.start(), last.end(), tuple(map(int, first[2].split(b'.')))


def replace_managed(raw, body, version='8.3.1'):
    """Only the recognized block changes; all prefix/suffix bytes survive."""
    target = tuple(map(int, version.split('.')))
    if len(target) != 3 or type(body) is not bytes or managed_span(body) is not None:
        raise ValueError('A version and unmanaged instruction body are required.')
    block = b'# BEGIN PROJECT MEMORY ' + version.encode('ascii') + b'\n' + body.rstrip(b'\r\n')
    block += b'\n# END PROJECT MEMORY ' + version.encode('ascii')
    span = managed_span(raw)
    if span:
        if span[2] > target:
            raise ValueError('Newer managed Project Memory block; downgrade refused.')
        return raw[:span[0]] + block + raw[span[1]:]
    separator = b'' if not raw or raw.endswith(b'\n') else b'\n'
    return raw + separator + block + b'\n'


def outside_preserved(before, after):
    a, b = managed_span(before), managed_span(after)
    if b is None:
        return False
    if a:
        return before[:a[0]] == after[:b[0]] and before[a[1]:] == after[b[1]:]
    prefix = after[:b[0]]
    return prefix == before + (b'' if not before or before.endswith(b'\n') else b'\n')


def rollback_managed(current, installed, previous):
    """Restore the previous block while keeping later unmanaged user edits."""
    now, new, old = managed_span(current), managed_span(installed), managed_span(previous)
    if not now or not new or current[now[0]:now[1]] != installed[new[0]:new[1]]:
        raise ValueError('Managed instructions changed after installation; review before rollback.')
    replacement = previous[old[0]:old[1]] if old else b''
    # Preserve every current byte outside the replaced block, including any
    # user additions since upgrade. An empty separator may remain on removal.
    return current[:now[0]] + replacement + current[now[1]:]


def owned(relative):
    if type(relative) is not str or '\\' in relative:
        return False
    path = Path(relative)
    if path.is_absolute() or relative != path.as_posix() or any(p in {'.', '..'} for p in path.parts):
        return False
    if relative in MANAGED or relative in {'project_memory/BOOT.md', 'project_memory/SKILL.md', 'project_memory/RELEASE-SCOPE.json'}:
        return True
    return (len(path.parts) >= 3 and path.parts[:2] in {
        ('project_memory', 'scripts'), ('project_memory', 'references'), ('project_memory', 'mcp-server')}
        and path.suffix in {'.py', '.sh', '.ps1', '.md', '.json', '.toml', '.txt'}
        and not any(p.startswith('.') for p in path.parts[2:]))


def state(path):
    path = plain(path)
    if not path.exists():
        return {'exists': False, 'sha256': None, 'mode': None}
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError('Upgrade files must be regular and have no hard-link aliases.')
    mode = stat.S_IMODE(info.st_mode)
    if os.name == 'nt':
        mode = 0o600 if mode & stat.S_IWRITE else 0o400
    return {'exists': True, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(), 'mode': mode}


def desired(raw, mode):
    if raw is None:
        return {'exists': False, 'sha256': None, 'mode': None}
    if type(raw) is not bytes or type(mode) is not int or mode < 0 or mode > 0o777:
        raise ValueError('Explicit file bytes and ordinary permission bits are required.')
    if os.name == 'nt':
        mode = 0o600 if mode & stat.S_IWRITE else 0o400
    return {'exists': True, 'sha256': hashlib.sha256(raw).hexdigest(), 'mode': mode}


def atomic_write(path, raw, mode=0o600):
    path = plain(path)
    if os.name == 'nt':
        import memory_v62_fs as fs
        fs.private_directory(path.parent)
        fs.write_bytes(path, raw)
        os.chmod(path, mode)
        return
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name('.pm650-' + uuid.uuid4().hex)
    try:
        with temporary.open('xb') as stream:
            os.chmod(temporary, mode)
            stream.write(raw); stream.flush(); os.fsync(stream.fileno())
        os.replace(temporary, path)
        sync_parent(path)
    finally:
        if temporary.exists():
            temporary.unlink()


def sync_parent(path):
    if os.name != 'nt':
        fd = os.open(path.parent, os.O_RDONLY)
        try: os.fsync(fd)
        finally: os.close(fd)


class FileBundle:
    allowed = staticmethod(owned)

    def __init__(self, project, payloads, *, rollback=False, historical=False):
        self.project = plain(project)
        self.payloads = dict(payloads)
        self.rollback = rollback
        if not self.payloads or not all(self.allowed(p) for p in self.payloads):
            raise ValueError('Only explicit owned code and managed instructions may change.')
        for relative, (raw, mode) in self.payloads.items():
            desired(raw, mode)
            path = plain(self.project / relative)
            state(path)
            if not rollback and raw is None:
                raise ValueError('An upgrade cannot delete files.')
            if relative in MANAGED and not rollback and not historical:
                before = path.read_bytes() if path.exists() else b''
                if not outside_preserved(before, raw):
                    raise ValueError('Unmanaged configuration bytes must be preserved exactly.')

    def protected(self):
        return {p: state(self.project / p) for p in PROTECTED}

    @classmethod
    def from_record(cls, project, audit, record):
        if record.get('sha256') != digest({k:v for k,v in record.items() if k!='sha256'}):
            raise ValueError('The original file-plan record changed.')
        if not all(cls.allowed(p) for p in record['files']):
            raise ValueError('Only owned code can be restored from an audit.')
        payloads = {}
        for relative, item in record['files'].items():
            path = plain(Path(audit) / 'installed-files' / relative)
            after = item['after']
            observed = state(path)
            if observed['exists'] != after['exists'] or observed['sha256'] != after['sha256']:
                raise ValueError('The installed-file audit changed.')
            raw = path.read_bytes() if after['exists'] else None
            if desired(raw, after['mode']) != after:
                raise ValueError('The installed-file audit changed.')
            payloads[relative] = (raw, after['mode'])
        return cls(project, payloads, rollback=record['rollback'], historical=True)

    def backup(self, audit, *, resume=False):
        audit = plain(audit)
        files = {}
        for relative, (raw, mode) in self.payloads.items():
            path = self.project / relative; before = state(path)
            backup = plain(audit / 'prior-files' / relative)
            if backup.exists() and (not resume or state(backup)['sha256'] != before['sha256']):
                raise ValueError('Never overwrite a retained prior file.')
            if before['exists']:
                if not backup.exists(): atomic_write(backup, path.read_bytes())
                if state(backup)['sha256'] != before['sha256']:
                    raise ValueError('Prior-file backup verification failed.')
            installed = plain(audit / 'installed-files' / relative)
            if raw is not None:
                expected = hashlib.sha256(raw).hexdigest()
                if installed.exists() and (not resume or state(installed)['sha256'] != expected):
                    raise ValueError('Never overwrite a retained installed file.')
                if not installed.exists(): atomic_write(installed, raw)
                if state(installed)['sha256'] != expected:
                    raise ValueError('Installed-file audit verification failed.')
            elif installed.exists():
                raise ValueError('Unexpected installed-file audit.')
            files[relative] = {'before': before, 'after': desired(raw, mode)}
        body = {'format': 1, 'project': str(self.project), 'files': files, 'protected': self.protected(), 'rollback': self.rollback}
        return {**body, 'sha256': digest(body)}

    def verify_record(self, audit, record):
        if (type(record) is not dict or set(record) != {'format', 'project', 'files', 'protected', 'rollback', 'sha256'}
                or record['format'] != 1 or record['project'] != str(self.project)
                or record['rollback'] != self.rollback or set(record['files']) != set(self.payloads)
                or record['sha256'] != digest({k: v for k, v in record.items() if k != 'sha256'})):
            raise ValueError('The exact file-plan record is required.')
        audit = plain(audit)
        for relative, item in record['files'].items():
            if item['after'] != desired(*self.payloads[relative]):
                raise ValueError('The exact file plan changed.')
            backup = plain(audit / 'prior-files' / relative)
            if item['before']['exists']:
                if state(backup)['sha256'] != item['before']['sha256']:
                    raise ValueError('The prior-file backup changed.')
            elif backup.exists():
                raise ValueError('Unexpected prior-file backup.')
            installed = plain(audit / 'installed-files' / relative)
            if item['after']['exists']:
                if state(installed)['sha256'] != item['after']['sha256']:
                    raise ValueError('The installed-file audit changed.')
            elif installed.exists():
                raise ValueError('Unexpected installed-file audit.')
        if self.protected() != record['protected']:
            raise ValueError('Protected project settings changed; preserve them and review.')

    def install(self, audit, record):
        self.verify_record(audit, record)
        # Preflight every path before changing any of them, then check again at
        # each write. Quiescence remains an external requirement, not a lock here.
        for relative, item in record['files'].items():
            if state(self.project / relative) not in (item['before'], item['after']):
                raise ValueError('An owned file changed after interruption; review before resuming.')
        for relative, (raw, mode) in self.payloads.items():
            path = self.project / relative; item = record['files'][relative]
            current = state(path)
            if current == item['after']:
                continue
            if current != item['before']:
                raise ValueError('An owned file changed during installation.')
            if raw is None:
                path.unlink(); sync_parent(path)
            else:
                atomic_write(path, raw, mode)
        self.verify_installed(audit, record)

    def verify_installed(self, audit, record):
        self.verify_record(audit, record)
        if any(state(self.project / p) != item['after'] for p, item in record['files'].items()):
            raise ValueError('Installed-file verification failed.')

    def rollback_payloads(self, audit, record):
        """Build a new rollback plan; the caller journals and coordinates it."""
        # Protected settings may have legitimately changed since the upgrade.
        # Verify the old record/backups without reasserting its stale settings.
        current_protected = self.protected()
        refreshed = {**record, 'protected': current_protected}
        refreshed['sha256'] = digest({k: v for k, v in refreshed.items() if k != 'sha256'})
        # Authenticate the original record before rebasing settings.
        if record['sha256'] != digest({k: v for k, v in record.items() if k != 'sha256'}):
            raise ValueError('The original file-plan record changed.')
        self.verify_record(audit, refreshed)
        result = {}
        for relative, item in record['files'].items():
            path = self.project / relative
            old = (Path(audit) / 'prior-files' / relative).read_bytes() if item['before']['exists'] else None
            if relative in MANAGED:
                if not path.is_file(): raise ValueError('Managed instructions are unavailable for rollback.')
                result[relative] = (rollback_managed(path.read_bytes(), self.payloads[relative][0], old or b''), state(path)['mode'])
            else:
                if state(path) != item['after']:
                    raise ValueError('Installed code changed; review before rollback.')
                result[relative] = (old, item['before']['mode'])
        return result
