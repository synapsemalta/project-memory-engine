# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""A simulated Windows for memory_v62_fs (7.8.0 Windows build tests): runs the module's own logic on any system.

The module calls Windows through ctypes. Here those calls reach an in-memory NTFS model instead: drives (type, file
system, volume serial), folders and files with owners and permission entries (built as real SID, ACL and ACE bytes,
so the module reads them exactly as it reads Windows' own), junctions, the case-sensitive flag, handles with share
modes (a folder held open without delete sharing cannot be renamed or deleted, as on Windows), file descriptors,
flushes, and a count of every Windows call. The module is loaded from its file with stand-ins for ctypes' Windows
parts, os, msvcrt, pathlib.Path and uuid, so nothing here touches a real disk or the real Windows API, and the same
checks run on a Mac, Linux or Windows.

What the model records (World.log) is what must not change between module versions: every folder and file made,
renamed, linked, deleted or re-permissioned, every write, and every flush, in order. World.calls counts each Windows
call by name.
"""
import collections
import contextlib
import ctypes
import errno
import io
import itertools
import ntpath
import os
import pathlib
import stat
import struct
import sys
import threading
import types
from unittest import mock

INVALID = ctypes.c_void_p(-1).value
READ_CONTROL, READ_ATTRIBUTES = 0x00020000, 0x80
GENERIC_READ, GENERIC_WRITE = 0x80000000, 0x40000000
DELETE = 0x00010000
BACKUP, NO_REPARSE = 0x02000000, 0x00200000
SHARE_READ, SHARE_WRITE, SHARE_DELETE = 1, 2, 4
FULL, MODIFY, READ_EXECUTE, APPEND = 0x1F01FF, 0x1301BF, 0x1200A9, 0x4
OI, CI, IO, INHERITED = 0x1, 0x2, 0x8, 0x10
SYSTEM, ADMINS, USERS, EVERYONE, AUTH_USERS = 'S-1-5-18', 'S-1-5-32-544', 'S-1-5-32-545', 'S-1-1-0', 'S-1-5-11'
CREATOR_OWNER, OWNER_RIGHTS = 'S-1-3-0', 'S-1-3-4'
TRUSTED_INSTALLER = 'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464'
ALICE = 'S-1-5-21-1111-2222-3333-1001'      # the account the module runs as
BOB = 'S-1-5-21-1111-2222-3333-1002'        # another account on the same PC
ACCOUNTS = {SYSTEM: ('NT AUTHORITY', 'SYSTEM'), ADMINS: ('BUILTIN', 'Administrators'),
            USERS: ('BUILTIN', 'Users'), EVERYONE: ('', 'Everyone'), AUTH_USERS: ('NT AUTHORITY', 'Authenticated Users'),
            ALICE: ('TESTPC', 'alice'), BOB: ('TESTPC', 'bob'), TRUSTED_INSTALLER: ('NT SERVICE', 'TrustedInstaller')}
SDDL_SIDS = {'SY': SYSTEM, 'BA': ADMINS}
SDDL_RIGHTS = {'FA': FULL}


def sid_bytes(text):
    parts = text.split('-')
    subs = [int(part) for part in parts[3:]]
    return (struct.pack('<BB', int(parts[1]), len(subs)) + int(parts[2]).to_bytes(6, 'big')
            + b''.join(struct.pack('<I', sub) for sub in subs))


def sid_string(raw):
    count = raw[1]
    authority = int.from_bytes(raw[2:8], 'big')
    return ('S-%d-%d' % (raw[0], authority)
            + ''.join('-%d' % sub for sub in struct.unpack('<%dI' % count, raw[8:8 + 4 * count])))


def acl_bytes(aces):
    body = b''
    for kind, flags, mask, sid in aces:
        raw = sid_bytes(sid)
        body += struct.pack('<BBHI', kind, flags, 8 + len(raw), mask) + raw
    return struct.pack('<BBHHH', 2, 0, 8 + len(body), len(aces), 0) + body


def parse_sddl(text):
    """The two descriptors the module builds: O:<sid>D:P(A;OICI;FA;;;<sid>)... and D:P(...)."""
    owner = None
    if text.startswith('O:'):
        owner, text = text[2:].split('D:', 1)
        text = 'D:' + text
    assert text.startswith('D:P('), text
    aces = []
    for entry in text[3:].strip('()').split(')('):
        kind, flags, rights, _, _, sid = entry.split(';')
        assert kind == 'A' and flags == 'OICI', entry
        aces.append((0, OI | CI, SDDL_RIGHTS[rights], SDDL_SIDS.get(sid, sid)))
    return owner, aces


class _SidAndAttributes(ctypes.Structure):
    _fields_ = [('sid', ctypes.c_void_p), ('attributes', ctypes.c_uint32)]


def _address(value):
    if isinstance(value, ctypes.c_void_p):
        return value.value
    if isinstance(value, ctypes.Array):
        return ctypes.addressof(value)
    return value


def _value(value):
    return getattr(value, 'value', value)


class Refused(OSError):
    """A refusal by the simulated Windows (winerror as Windows would set it)."""


ERRNO = {2: errno.ENOENT, 3: errno.ENOENT, 5: errno.EACCES, 32: errno.EACCES, 33: errno.EACCES, 80: errno.EEXIST,
         183: errno.EEXIST, 145: errno.ENOTEMPTY}


def win_error(code, text=None):
    error = OSError(ERRNO.get(code, errno.EINVAL), text or ('[WinError %d] simulated' % code))
    error.winerror = code
    return error


class Node:
    def __init__(self, world, kind, owner, aces, serial):
        self.kind, self.owner, self.aces, self.serial = kind, owner, aces, serial
        self.children = {}            # lower-case name -> (name, Node)
        self.reparse = None           # a junction: the path it leads to
        self.case_sensitive = False
        self.data = bytearray()
        self.index = next(world.indexes)
        self.links = 1
        self.written = next(world.clock)


class Handle:
    def __init__(self, node, path, access, share, kind):
        self.node, self.path, self.access, self.share, self.kind = node, path, access, share, kind
        self.open = True


class Fn:
    """A Windows function: callable, counted, and open to argtypes/restype like a ctypes function."""

    def __init__(self, world, name, body):
        self.world, self.name, self.body = world, name, body

    def __call__(self, *args):
        self.world.calls[self.name] += 1
        return self.body(*args)


class World:
    """One simulated PC. Built with drive() and folder()/file(); changed by the tests with grant(), rename() etc."""

    def __init__(self, user=ALICE):
        self.user = user
        self.drives = {}                  # 'C:' -> {'serial', 'kind', 'fs', 'root'}
        self.handles, self.fds, self.memory, self.descriptors, self.acls = {}, {}, {}, {}, {}
        self.indexes, self.clock = itertools.count(1000), itertools.count(1)
        self.handle_ids, self.fd_ids = itertools.count(0x100, 4), itertools.count(10000)
        self.calls, self.log = collections.Counter(), []
        self.last = threading.local()
        self.impersonating = False
        self.environ = {'USERPROFILE': 'C:\\Users\\alice', 'CODEX_HOME': 'C:\\Users\\alice\\.codex'}
        self.kernel32 = types.SimpleNamespace()
        self.advapi32 = types.SimpleNamespace()
        for name in ('CreateFileW', 'CloseHandle', 'FlushFileBuffers', 'GetFileInformationByHandle',
                     'GetFileInformationByHandleEx', 'GetFileAttributesW', 'GetVolumePathNameW', 'GetVolumeInformationW',
                     'GetDriveTypeW', 'CreateDirectoryW', 'CreateHardLinkW', 'MoveFileExW', 'DeleteFileW',
                     'GetCurrentProcess', 'GetCurrentThread', 'LocalFree', 'GetComputerNameW'):
            setattr(self.kernel32, name, Fn(self, name, getattr(self, name)))
        for name in ('OpenProcessToken', 'OpenThreadToken', 'GetTokenInformation', 'ConvertSidToStringSidW',
                     'ConvertStringSecurityDescriptorToSecurityDescriptorW', 'GetSecurityInfo', 'GetAclInformation',
                     'GetAce', 'LookupAccountSidW', 'GetSecurityDescriptorDacl', 'SetNamedSecurityInfoW'):
            setattr(self.advapi32, name, Fn(self, name, getattr(self, name)))

    # ---- building and changing the world (the test's own actions, not the module's) ----------------------------
    def drive(self, letter, serial, *, kind=3, fs='NTFS', owner=TRUSTED_INSTALLER, aces=None):
        aces = aces if aces is not None else [
            (0, OI | CI, FULL, SYSTEM), (0, OI | CI, FULL, ADMINS), (0, OI | CI, READ_EXECUTE, USERS),
            (0, 0, APPEND, AUTH_USERS), (0, OI | CI | IO, MODIFY, AUTH_USERS), (0, OI | CI | IO, FULL, CREATOR_OWNER)]
        self.drives[letter.upper() + ':'] = {'serial': serial, 'kind': kind, 'fs': fs,
                                            'root': Node(self, 'dir', owner, aces, serial)}

    def folder(self, path, *, owner=None, aces=None, inherit=True):
        """A folder made by someone else (setup): owner and entries given, or inherited as Windows would."""
        parent, name = self._parent(path)
        if aces is None:
            aces = [(kind, (flags & ~IO) | INHERITED, mask, sid) for kind, flags, mask, sid in parent.aces
                    if flags & CI] if inherit else []
        node = Node(self, 'dir', owner or self.user, aces, parent.serial)
        node.case_sensitive = parent.case_sensitive
        parent.children[name.lower()] = (name, node)
        return node

    def file(self, path, data=b'', *, owner=None, aces=None):
        parent, name = self._parent(path)
        if aces is None:
            aces = [(kind, (flags & ~IO) | INHERITED, mask, sid) for kind, flags, mask, sid in parent.aces if flags & OI]
        node = Node(self, 'file', owner or self.user, aces, parent.serial)
        node.data = bytearray(data)
        parent.children[name.lower()] = (name, node)
        return node

    def node(self, path, *, follow=True):
        return self._resolve(path, follow_last=follow)[0]

    def grant(self, path, sid, mask, flags=0):
        self.node(path, follow=False).aces.append((0, flags, mask, sid))

    def set_owner(self, path, sid):
        self.node(path, follow=False).owner = sid

    def junction(self, path, target):
        node = self.folder(path, aces=[(0, OI | CI, FULL, self.user), (0, OI | CI, FULL, SYSTEM)])
        node.reparse = target
        return node

    def rename(self, source, target):
        """Another program renames a folder or file (Windows refuses while it is held without delete sharing)."""
        if not self.MoveFileExW(source, target, 0):
            raise win_error(self.error())

    def remove_tree(self, path):
        parent, name = self._parent(path)
        node = parent.children[name.lower()][1]
        self._check_delete(node, directory_tree=True)
        del parent.children[name.lower()]

    def replace_volume(self, letter, serial):
        """Another disk now has this drive letter: the same folders, on a volume with another serial."""
        drive = self.drives[letter.upper() + ':']
        drive['serial'] = serial

        def copy(node):
            fresh = Node(self, node.kind, node.owner, list(node.aces), serial)
            fresh.reparse, fresh.case_sensitive, fresh.data = node.reparse, node.case_sensitive, bytearray(node.data)
            fresh.children = {key: (name, copy(child)) for key, (name, child) in node.children.items()}
            return fresh
        drive['root'] = copy(drive['root'])

    def snapshot(self):
        """Every folder and file with what the checks look at, and every file's bytes."""
        out = {}

        def walk(node, path):
            out[path] = (node.kind, node.owner, None if node.aces is None else tuple(node.aces), node.reparse,
                         node.case_sensitive,
                         bytes(node.data) if node.kind == 'file' else None, node.links)
            for key in sorted(node.children):
                name, child = node.children[key]
                walk(child, ntpath.join(path, name))
        for letter in sorted(self.drives):
            walk(self.drives[letter]['root'], letter + '\\')
        return out

    def open_handles(self):
        return sorted(h.path for h in self.handles.values() if h.open and h.kind != 'token')

    # ---- paths ----------------------------------------------------------------------------------------------
    def _split(self, path):
        drive, tail = ntpath.splitdrive(os.fspath(path))
        if drive.upper() not in self.drives:
            raise win_error(3)
        return drive.upper(), [part for part in tail.replace('/', '\\').split('\\') if part]

    def _resolve(self, path, *, follow_last=True, hops=0):
        """(node, parent, name) for a path, following junctions on the way (and at the end when follow_last)."""
        if hops > 16:
            raise win_error(1921)
        drive, parts = self._split(path)
        node, parent, name = self.drives[drive]['root'], None, None
        for position, part in enumerate(parts):
            if node.kind != 'dir':
                raise win_error(3)
            entry = node.children.get(part.lower())
            if entry is None:
                raise win_error(2 if position == len(parts) - 1 else 3)
            parent, (name, node) = node, entry
            last = position == len(parts) - 1
            if node.reparse and (follow_last or not last):
                rest = parts[position + 1:]
                return self._resolve(ntpath.join(node.reparse, *rest) if rest else node.reparse,
                                     follow_last=follow_last, hops=hops + 1)
        return node, parent, name

    def _parent(self, path):
        drive, parts = self._split(path)
        if not parts:
            raise win_error(5)
        parent = self._resolve(drive + '\\' + '\\'.join(parts[:-1]))[0]
        if parent.kind != 'dir':
            raise win_error(3)
        return parent, parts[-1]

    def exists(self, path):
        try:
            self._resolve(path)
            return True
        except OSError:
            return False

    # ---- errors ---------------------------------------------------------------------------------------------
    def fail(self, code, result=0):
        self.last.code = code
        return result

    def error(self):
        return getattr(self.last, 'code', 0)

    # ---- sharing ---------------------------------------------------------------------------------------------
    @staticmethod
    def _data(access):
        read = bool(access & (GENERIC_READ | 0x1 | 0x20))
        write = bool(access & (GENERIC_WRITE | 0x2 | 0x4))
        return read, write, bool(access & DELETE)

    def _shared(self, node, access, share):
        read, write, delete = self._data(access)
        for other in self.handles.values():
            if not other.open or other.node is not node or other.kind == 'token':
                continue
            o_read, o_write, o_delete = self._data(other.access)
            if ((read and not other.share & SHARE_READ) or (write and not other.share & SHARE_WRITE)
                    or (delete and not other.share & SHARE_DELETE) or (o_read and not share & SHARE_READ)
                    or (o_write and not share & SHARE_WRITE) or (o_delete and not share & SHARE_DELETE)):
                return False
        return True

    def _below(self, node):
        for _, child in node.children.values():
            yield child
            yield from self._below(child)

    def _check_delete(self, node, *, directory_tree=False):
        """Renaming or deleting needs delete access: refused while a handle without delete sharing is open on it,
        and (a folder) while anything inside it is open."""
        if not self._shared(node, DELETE, SHARE_READ | SHARE_WRITE | SHARE_DELETE):
            raise win_error(32)
        if node.kind == 'dir':
            inside = set(map(id, self._below(node)))
            if any(h.open and id(h.node) in inside for h in self.handles.values()):
                raise win_error(5)

    # ---- kernel32 ---------------------------------------------------------------------------------------------
    def CreateFileW(self, path, access, share, security, disposition, flags, template):
        try:
            drive, parts = self._split(path)
            if parts:
                parent, name = self._parent(path)
                entry = parent.children.get(name.lower())
                node = entry[1] if entry else None
            else:                                   # the drive's root folder
                parent, name, node = None, None, self.drives[drive]['root']
        except OSError as error:
            return self.fail(error.winerror, INVALID)
        if node is not None and node.reparse and not flags & NO_REPARSE:
            try:
                node = self._resolve(node.reparse)[0]
            except OSError as error:
                return self.fail(error.winerror, INVALID)
        existed = node is not None
        if disposition == 3 and not existed:
            return self.fail(2, INVALID)
        if disposition == 1 and existed:
            return self.fail(80, INVALID)
        if not existed:
            owner, aces = self._security(security, parent, 'file')
            node = Node(self, 'file', owner, aces, parent.serial)
            parent.children[name.lower()] = (name, node)
            self.log.append(('create', str(path)))
        if node.kind == 'dir' and not flags & BACKUP:
            return self.fail(5, INVALID)
        if not self._shared(node, access, share):
            return self.fail(32, INVALID)
        number = next(self.handle_ids)
        self.handles[number] = Handle(node, str(path), access, share, node.kind)
        self.last.code = 183 if (existed and disposition == 4) else 0
        return number

    def _security(self, security, parent, kind):
        if security is None:
            inherited = OI if kind == 'file' else CI
            return self.user, [(k, (f & ~IO) | INHERITED, m, s) for k, f, m, s in parent.aces if f & inherited]
        descriptor = security._obj.descriptor
        owner, aces = self.descriptors[descriptor]
        return owner or self.user, list(aces)

    def _handle(self, number):
        handle = self.handles.get(_value(number))
        return handle if handle is not None and handle.open else None

    def CloseHandle(self, number):
        handle = self._handle(number)
        if handle is None:
            return self.fail(6)
        handle.open = False
        return 1

    def FlushFileBuffers(self, number):
        handle = self._handle(number)
        if handle is None:
            return self.fail(6)
        if not handle.access & (GENERIC_WRITE | 0x2):
            return self.fail(5)
        self.log.append(('flush', handle.path))
        return 1

    def GetFileInformationByHandle(self, number, pointer):
        handle = self._handle(number)
        if handle is None:
            return self.fail(6)
        node, info = handle.node, pointer._obj
        info.attributes = (0x10 if node.kind == 'dir' else 0x20) | (0x400 if node.reparse else 0)
        info.volume = node.serial
        info.index_high, info.index_low = node.index >> 32, node.index & 0xFFFFFFFF
        info.size_high, info.size_low = 0, len(node.data)
        info.written.high, info.written.low = 0, node.written
        info.links = node.links
        return 1

    def GetFileInformationByHandleEx(self, number, kind, pointer, size):
        handle = self._handle(number)
        if handle is None or kind != 23:
            return self.fail(87)
        pointer._obj.value = 1 if handle.node.case_sensitive else 0
        return 1

    def GetFileAttributesW(self, path):
        try:
            node = self._resolve(path, follow_last=False)[0]
        except OSError as error:
            self.last.code = error.winerror
            return 0xFFFFFFFF
        return (0x10 if node.kind == 'dir' else 0x20) | (0x400 if node.reparse else 0)

    def GetVolumePathNameW(self, path, buffer, size):
        drive = ntpath.splitdrive(path)[0]
        if drive.upper() not in self.drives:
            return self.fail(3)
        buffer.value = drive + '\\'
        return 1

    def GetDriveTypeW(self, root):
        drive = self.drives.get(ntpath.splitdrive(root)[0].upper())
        return drive['kind'] if drive else 1

    def GetVolumeInformationW(self, root, name, name_size, serial, maximum, flags, filesystem, size):
        drive = self.drives.get(ntpath.splitdrive(root)[0].upper())
        if drive is None:
            return self.fail(3)
        serial._obj.value, maximum._obj.value, flags._obj.value = drive['serial'], 255, 0
        filesystem.value = drive['fs']
        return 1

    def CreateDirectoryW(self, path, security):
        try:
            parent, name = self._parent(path)
        except OSError as error:
            return self.fail(error.winerror)
        if name.lower() in parent.children:
            return self.fail(183)
        owner, aces = self._security(security, parent, 'dir')
        node = Node(self, 'dir', owner, aces, parent.serial)
        node.case_sensitive = parent.case_sensitive
        parent.children[name.lower()] = (name, node)
        self.log.append(('mkdir', str(path)))
        return 1

    def CreateHardLinkW(self, new, existing, security):
        try:
            node = self._resolve(existing)[0]
            parent, name = self._parent(new)
        except OSError as error:
            return self.fail(error.winerror)
        if node.kind != 'file':
            return self.fail(5)
        if name.lower() in parent.children:
            return self.fail(183)
        parent.children[name.lower()] = (name, node)
        node.links += 1
        self.log.append(('link', str(new), str(existing)))
        return 1

    def MoveFileExW(self, source, target, flags):
        try:
            node, parent, name = self._resolve(source, follow_last=False)
            self._check_delete(node)
            new_parent, new_name = self._parent(target)
        except OSError as error:
            return self.fail(error.winerror)
        entry = new_parent.children.get(new_name.lower())
        if entry is not None and entry[1] is not node:
            if not flags & 1:
                return self.fail(183)
            if entry[1].kind == 'dir':
                return self.fail(5)
            try:
                self._check_delete(entry[1])
            except OSError:
                return self.fail(5)
            entry[1].links -= 1
        del parent.children[name.lower()]
        new_parent.children[new_name.lower()] = (new_name, node)
        self.log.append(('move', str(source), str(target)))
        return 1

    def DeleteFileW(self, path):
        try:
            node, parent, name = self._resolve(path, follow_last=False)
            if node.kind == 'dir':
                raise win_error(5)
            self._check_delete(node)
        except OSError as error:
            return self.fail(error.winerror)
        del parent.children[name.lower()]
        node.links -= 1
        self.log.append(('delete', str(path)))
        return 1

    def GetCurrentProcess(self):
        return -1

    def GetCurrentThread(self):
        return -2

    def LocalFree(self, pointer):
        self.memory.pop(_address(pointer), None)
        return None

    def GetComputerNameW(self, buffer, size):
        buffer.value = 'TESTPC'
        return 1

    # ---- advapi32 ---------------------------------------------------------------------------------------------
    def OpenThreadToken(self, thread, access, as_self, token):
        if not self.impersonating:
            return self.fail(1008)
        return self.OpenProcessToken(None, access, token)

    def OpenProcessToken(self, process, access, token):
        number = next(self.handle_ids)
        self.handles[number] = Handle(None, '<token>', 0, 7, 'token')
        token._obj.value = number
        return 1

    def GetTokenInformation(self, token, kind, buffer, size, needed):
        raw = sid_bytes(self.user)
        total = ctypes.sizeof(_SidAndAttributes) + len(raw)
        if buffer is None or _value(size) < total:
            needed._obj.value = total
            return self.fail(122)
        base = ctypes.addressof(buffer)
        ctypes.memmove(base + ctypes.sizeof(_SidAndAttributes), raw, len(raw))
        entry = _SidAndAttributes.from_address(base)
        entry.sid, entry.attributes = base + ctypes.sizeof(_SidAndAttributes), 0
        return 1

    def _keep(self, data):
        buffer = ctypes.create_string_buffer(bytes(data), max(len(data), 1))
        self.memory[ctypes.addressof(buffer)] = buffer
        return ctypes.addressof(buffer)

    def _read_sid(self, pointer):
        address = _address(pointer)
        if not address:
            return None
        head = ctypes.string_at(address, 8)
        if head[0] != 1 or head[1] > 15:
            return None
        return ctypes.string_at(address, 8 + 4 * head[1])

    def ConvertSidToStringSidW(self, pointer, result):
        raw = self._read_sid(pointer)
        if raw is None:
            return self.fail(1337 if _address(pointer) else 87)
        text = ctypes.create_unicode_buffer(sid_string(raw))
        self.memory[ctypes.addressof(text)] = text
        result._obj.value = ctypes.addressof(text)
        return 1

    def ConvertStringSecurityDescriptorToSecurityDescriptorW(self, sddl, revision, descriptor, size):
        address = self._keep(b'\0' * 64)
        self.descriptors[address] = parse_sddl(sddl)
        descriptor._obj.value, size._obj.value = address, 64
        return 1

    def GetSecurityDescriptorDacl(self, descriptor, present, dacl, defaulted):
        owner, aces = self.descriptors[_address(descriptor)]
        address = self._keep(acl_bytes(aces))
        self.acls[address] = aces
        present._obj.value, dacl._obj.value, defaulted._obj.value = 1, address, 0
        return 1

    def SetNamedSecurityInfoW(self, path, kind, information, owner, group, dacl, sacl):
        try:
            node = self._resolve(path)[0]
        except OSError as error:
            return error.winerror
        node.aces = list(self.acls[_address(dacl)])
        self.log.append(('protect', str(path)))
        return 0

    def GetSecurityInfo(self, number, kind, information, owner, group, dacl, sacl, descriptor):
        handle = self._handle(number)
        if handle is None:
            return 6
        node = handle.node
        owner_raw = sid_bytes(node.owner) if node.owner else b''
        acl_raw = acl_bytes(node.aces) if node.aces is not None else b''
        address = self._keep(owner_raw + acl_raw)
        owner._obj.value = address if owner_raw else None
        dacl._obj.value = address + len(owner_raw) if node.aces is not None else None
        descriptor._obj.value = address
        return 0

    def GetAclInformation(self, acl, size, length, kind):
        address = _address(acl)
        revision, _, total, count, _ = struct.unpack('<BBHHH', ctypes.string_at(address, 8))
        info = size._obj
        info.count, info.used, info.free = count, total, 0
        return 1

    def GetAce(self, acl, index, ace):
        address = _address(acl)
        count = struct.unpack('<H', ctypes.string_at(address + 4, 2))[0]
        if index >= count:
            return self.fail(87)
        offset = 8
        for _ in range(index):
            offset += struct.unpack('<H', ctypes.string_at(address + offset + 2, 2))[0]
        ace._obj.value = address + offset
        return 1

    def LookupAccountSidW(self, system, pointer, name, name_size, domain, domain_size, use):
        raw = self._read_sid(pointer)
        account = ACCOUNTS.get(sid_string(raw)) if raw else None
        if account is None:
            return self.fail(1332)
        domain.value, name.value = account
        return 1

    # ---- file descriptors (msvcrt and os stand-ins) --------------------------------------------------------------
    def open_osfhandle(self, number, flags):
        fd = next(self.fd_ids)
        self.fds[fd] = (number, flags)
        return fd

    def get_osfhandle(self, fd):
        return self.fds[fd][0]

    def _fd_handle(self, fd):
        entry = self.fds.get(fd)
        handle = self._handle(entry[0]) if entry else None
        if handle is None:
            raise OSError(errno.EBADF, 'Bad file descriptor')
        return handle

    def fsync(self, fd):
        handle = self._fd_handle(fd)
        if not handle.access & (GENERIC_WRITE | 0x2):
            raise OSError(errno.EBADF, 'Bad file descriptor')
        self.log.append(('fsync', handle.path))

    def fstat(self, fd):
        node = self._fd_handle(fd).node
        return types.SimpleNamespace(st_mode=stat.S_IFREG | 0o666, st_ino=node.index, st_dev=node.serial,
                                     st_nlink=node.links, st_size=len(node.data), st_mtime_ns=node.written * 1000,
                                     st_ctime_ns=node.index)

    def close_fd(self, fd):
        handle = self._fd_handle(fd)
        handle.open = False
        del self.fds[fd]

    def unlink(self, path):
        if not self.DeleteFileW(str(path)):
            raise win_error(self.error())

    def stat(self, path):
        node = self._resolve(path)[0]
        return types.SimpleNamespace(st_mtime_ns=node.written * 1000, st_size=len(node.data), st_mode=stat.S_IFREG)

    def read(self, path):
        return bytes(self._resolve(path)[0].data)

    def open_text(self, path, mode='r', encoding=None, **options):
        data = self.read(path)
        return io.BytesIO(data) if 'b' in mode else io.StringIO(data.decode(encoding or 'utf-8'))

    # ---- the module's view of all this ---------------------------------------------------------------------
    def stand_ins(self):
        world = self

        class Stream(io.RawIOBase):
            def __init__(self, fd, mode):
                self.fd, self.mode, self.position = fd, mode, 0

            def readable(self):
                return 'r' in self.mode or '+' in self.mode

            def writable(self):
                return 'w' in self.mode or '+' in self.mode

            def fileno(self):
                return self.fd

            def seekable(self):
                return True

            def seek(self, offset, whence=0):
                size = len(world._fd_handle(self.fd).node.data)
                self.position = {0: offset, 1: self.position + offset, 2: size + offset}[whence]
                return self.position

            def tell(self):
                return self.position

            def readinto(self, buffer):
                data = world._fd_handle(self.fd).node.data[self.position:self.position + len(buffer)]
                buffer[:len(data)] = data
                self.position += len(data)
                return len(data)

            def write(self, data):
                node = world._fd_handle(self.fd).node
                node.data[self.position:self.position + len(data)] = data
                self.position += len(data)
                node.written = next(world.clock)
                world.log.append(('write', world._fd_handle(self.fd).path, len(data)))
                return len(data)

            def close(self):
                if not self.closed:
                    world.close_fd(self.fd)
                super().close()

        def fdopen(fd, mode='r', *args, **kwargs):
            return io.BufferedRandom(Stream(fd, mode)) if '+' in mode else (
                io.BufferedWriter(Stream(fd, mode)) if 'w' in mode else io.BufferedReader(Stream(fd, mode)))

        os_shim = types.SimpleNamespace(
            name='nt', O_RDWR=os.O_RDWR, O_RDONLY=os.O_RDONLY, O_BINARY=0x8000, fspath=os.fspath,
            environ=self.environ, fdopen=fdopen, fsync=self.fsync, fstat=self.fstat, close=self.close_fd,
            unlink=self.unlink, stat=self.stat,
            path=types.SimpleNamespace(join=ntpath.join, exists=self.exists, dirname=ntpath.dirname,
                                       basename=ntpath.basename,
                                       expanduser=lambda text: text.replace('~', self.environ['USERPROFILE'])))

        class Path(pathlib.PureWindowsPath):
            def exists(self):
                return world.exists(str(self))

            def is_dir(self):
                return world.exists(str(self)) and world.node(str(self)).kind == 'dir'

            def is_file(self):
                return world.exists(str(self)) and world.node(str(self)).kind == 'file'

            def read_bytes(self):
                return world.read(str(self))

        class CtypesShim(types.ModuleType):
            def __getattr__(self, name):
                return getattr(ctypes, name)

        shim = CtypesShim('ctypes_on_simulated_windows')
        shim.WinDLL = lambda name, use_last_error=False: {'kernel32': self.kernel32, 'advapi32': self.advapi32}[name]
        shim.get_last_error = self.error
        shim.set_last_error = lambda code: self.fail(code, None)
        shim.WinError = lambda code=None, descr=None: win_error(self.error() if code is None else code, descr)
        msvcrt = types.SimpleNamespace(open_osfhandle=self.open_osfhandle, get_osfhandle=self.get_osfhandle)
        return shim, os_shim, Path, msvcrt


def load(path, world, *, process=None):
    """The storage module from `path`, exactly as written, running on `world`. Its per-process verdicts (7.8.0) are
    its own, or `process` when two copies should share them as copies in one process do."""
    shim, os_shim, path_class, msvcrt = world.stand_ins()
    raw = pathlib.Path(path).read_bytes()
    module = types.ModuleType('pm_simulated_windows_fs')
    module.__file__ = str(path)
    exec(compile(raw, str(path), 'exec'), module.__dict__)
    counter = itertools.count(1)
    module.C, module.os, module.Path, module.open = shim, os_shim, path_class, world.open_text
    module.uuid = types.SimpleNamespace(uuid4=lambda: types.SimpleNamespace(hex='%032x' % next(counter)))
    module.simulated_msvcrt = msvcrt
    if hasattr(module, '_process'):
        module._process = process if process is not None else fresh_process()
    return module


def fresh_process():
    return types.SimpleNamespace(volumes={}, system={}, sids={})


@contextlib.contextmanager
def windows(module):
    """While the module runs: its `import msvcrt` finds the stand-in."""
    with mock.patch.dict(sys.modules, {'msvcrt': module.simulated_msvcrt}):
        yield


def standard_world(user=ALICE, serial=0x1A2B3C4D):
    """A PC like the test machines: C:\\ (TrustedInstaller; users may only add folders), C:\\Users (SYSTEM; users
    read), the account's own folder and the project below it, inherited from the account's folder."""
    world = World(user)
    world.drive('C', serial)
    world.folder('C:\\Users', owner=SYSTEM, aces=[
        (0, OI | CI, FULL, SYSTEM), (0, OI | CI, FULL, ADMINS), (0, 0, READ_EXECUTE, USERS),
        (0, OI | CI | IO, GENERIC_READ | 0x20000000, USERS), (0, 0, READ_EXECUTE, EVERYONE),
        (0, OI | CI | IO, GENERIC_READ | 0x20000000, EVERYONE)])
    world.folder('C:\\Users\\alice', owner=SYSTEM, aces=[
        (0, OI | CI, FULL, SYSTEM), (0, OI | CI, FULL, ADMINS), (0, OI | CI, FULL, user)])
    for path in ('C:\\Users\\alice\\AppData', 'C:\\Users\\alice\\AppData\\Local',
                 'C:\\Users\\alice\\AppData\\Local\\Temp', 'C:\\Users\\alice\\AppData\\Local\\Temp\\pm-test',
                 'C:\\Users\\alice\\AppData\\Local\\Temp\\pm-test\\Shop'):
        world.folder(path)
    return world


PROJECT = 'C:\\Users\\alice\\AppData\\Local\\Temp\\pm-test\\Shop'
MEMORY = PROJECT + '\\project_memory'
