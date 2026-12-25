# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Windows local-NTFS persistence primitives; no installation on import.

The admitted profile trusts the current user, SYSTEM and local administrators.
It excludes reparse traversal, network/removable storage and permissive owned
objects. An existing ancestor is the durable bootstrap anchor. Successful
flush completion is conditional on the OS/storage stack honoring its contract.
These functions do not certify a host, authorize a request, or enable handoff.
"""
from __future__ import annotations

import contextlib
import contextvars
import ctypes as C
import errno
import hashlib
import json
import ntpath
import os
from pathlib import Path
import re
import sys
import threading
import time
import types
import uuid


class WindowsStorageError(OSError):
    def __init__(self, message, *, publication="not_published", purpose="storage",
                 native_error=None, reason=None, path=None, principal=None):
        super().__init__(errno.EIO, message)
        self.code = "PLATFORM_DURABILITY_UNAVAILABLE"
        self.publication = publication
        self.purpose = purpose
        self.native_error = native_error
        # 6.7.0 Windows build 2 (W23): why, where and who, so Setup can say it in plain words.
        self.reason = reason
        self.path = path
        self.principal = principal

    def plain(self):
        """(what is wrong, what to do) in plain words, or None when there is no plain reason."""
        return plain_reason(self.reason, self.path, self.principal)


def plain_reason(reason, path=None, principal=None):
    """6.7.0 Windows build 2 (W23): the storage refusal in words a person can act on.

    The check itself is unchanged; only the explanation is new. A folder straight under
    C:\\ (C:\\Projects, C:\\Websites) inherits "Authenticated Users: Modify", which is the
    common case behind "Storage grants access to an untrusted principal"."""
    where = ('the folder ' + str(path)) if path else 'a folder on this project\'s path'
    who = principal or 'another account'
    if reason == 'untrusted_principal':
        return ('Windows lets other accounts on this PC change or delete ' + where + ' (' + who
                + ' has write access). Project Memory keeps its notebook only where just you, Windows '
                'and administrators can change things, so nobody else can swap or delete it.',
                'Move the project into your own user folder (C:\\Users\\<you>\\...) and set it up there, '
                'or open that folder\'s Properties > Security and remove write access for ' + who
                + '. Folders straight under C:\\ get this access from Windows by default.')
    if reason == 'reparse':
        return (where[0].upper() + where[1:] + ' is a link or a cloud-synced folder (for example OneDrive).',
                'Move the project to a normal folder on this PC that is not synced, then set it up there.')
    if reason == 'not_fixed':
        return ('The project is on a network, USB or other removable drive.',
                "Move it to this PC's own drive, then set it up there.")
    if reason == 'not_ntfs':
        return ("The project's drive is not formatted as NTFS.",
                "Move the project to this PC's main drive (C:), then set it up there.")
    if reason == 'case_sensitive':
        return (where[0].upper() + where[1:] + ' treats upper and lower case letters as different '
                '(usually turned on for WSL).',
                'Use a normal folder, or turn it off with: fsutil file setCaseSensitiveInfo "'
                + (str(path) if path else '<folder>') + '" disable')
    if reason == 'owner':
        return (where[0].upper() + where[1:] + ' belongs to another account (' + who + ').',
                'Use a folder you own, or take ownership in its Properties > Security > Advanced.')
    if reason == 'path_form':
        return ('The project path is not a normal drive path.',
                'Use a folder like C:\\Users\\<you>\\Projects\\<name>.')
    if reason == 'dacl_unsupported':
        return (where[0].upper() + where[1:] + ' has unusual Windows permissions that Project Memory cannot check.',
                'Use a folder inside your own user folder (C:\\Users\\<you>\\...).')
    if reason == 'volume_changed':
        return ("The project's drive changed while Project Memory was using it (another disk now has its letter).",
                'Try again. If it happens again, keep the project on a drive that stays connected.')
    return None


# 6.7.0 Windows build 2 (W25). Codex's Windows sandbox gives its own local accounts and its
# per-workspace capability SIDs write access to the projects it works in (OpenAI codex,
# codex-rs/windows-sandbox-rs: CodexSandboxUsers, CodexSandboxOffline/Online, and the random
# S-1-5-21-a-b-c-d SIDs it records in CODEX_HOME\cap_sid, which Windows shows as "Account
# Unknown"). They are admitted on the folders ABOVE the notebook only, never on Project
# Memory's own private files, and every one admitted is recorded so Setup can say so.
_CODEX_ACCOUNTS = frozenset({"codexsandboxusers", "codexsandboxoffline", "codexsandboxonline"})
_CAP_SID = re.compile(r"S-1-5-21-[0-9]{1,10}-[0-9]{1,10}-[0-9]{1,10}-[0-9]{1,10}")
_codex_cache = {}
_codex_admitted = set()


def _codex_capability_sids():
    home = os.environ.get("CODEX_HOME") or os.path.join(
        os.environ.get("USERPROFILE") or os.path.expanduser("~"), ".codex")
    path = os.path.join(home, "cap_sid")
    try:
        status = os.stat(path)
    except OSError:
        return frozenset()
    key = (path, status.st_mtime_ns, status.st_size)
    cached = _codex_cache.get("sids")
    if cached and cached[0] == key:
        return cached[1]
    found = set()
    if status.st_size <= 1024 * 1024:
        try:
            with open(path, encoding="utf-8") as stream:
                data = json.load(stream)
        except (OSError, ValueError):
            data = None
        if isinstance(data, dict):
            values = [data.get("workspace")]
            for name in ("workspace_by_cwd", "writable_root_by_path"):
                mapping = data.get(name)
                if isinstance(mapping, dict):
                    values.extend(mapping.values())
            found = {value for value in values if isinstance(value, str) and _CAP_SID.fullmatch(value)}
    result = frozenset(found)
    _codex_cache["sids"] = (key, result)
    return result


def codex_principals_admitted():
    """Codex sandbox principals this process admitted on a project path (W25), for Setup's note."""
    return sorted(_codex_admitted)


def reset_codex_principals_admitted():
    _codex_admitted.clear()


_scope = contextvars.ContextVar("pm62_windows_fs_scope", default=None)
# 6.7.1 (W32): folders an enclosing call on this thread holds open, already checked:
# {path: (checked as private, live flag, thread)}. A folder held open without delete sharing
# cannot be renamed, replaced or deleted, and its check showed that only trusted accounts can
# change its owner or permissions, so checking it again inside the same hold proves nothing
# new. Every call still opens and checks each folder it does not already hold, and always
# checks the object it acts on itself. Nothing is remembered once the hold ends: the live flag
# goes false, so even a copied context cannot reuse it.
_held = contextvars.ContextVar("pm62_windows_fs_held", default=None)
# 7.3.0 Windows build (W27): the folders flushed in the current flush batch and not changed by this module since
# ({path}), or None outside a batch. A folder flushed once in a batch is not flushed again until something here
# adds or removes an entry in it (_changed); other processes flush their own changes. A request capture archives
# up to 64 waiting messages in one batch: each archive asked for about 30 folder flushes, mostly of the same
# unchanged folders, which took Windows past the call's 30 s deadline (several hosted test runs).
_flushed = contextvars.ContextVar("pm62_windows_fs_flushed", default=None)


@contextlib.contextmanager
def flush_batch():
    """7.3.0 Windows build (W27): publications in which an unchanged folder is flushed once."""
    if _flushed.get() is not None:
        yield                                   # nested: the enclosing batch keeps its record
        return
    token = _flushed.set(set())
    try:
        yield
    finally:
        _flushed.reset(token)


def _changed(*folders):
    """An entry was added to or removed from these folders (W27): their next flush happens again."""
    record = _flushed.get()
    if record is not None:
        for folder in folders:
            record.discard(str(_path(folder)))


# 7.8.0 Windows build: the holds of the engine operations running on this thread (innermost first, see operation()).
# An engine operation keeps the folders on the way to its root (the drive down to the project's memory folder) open
# and checked from the first storage call that walks them until the operation ends, as a call already does for its
# own walk. The engine never renames or deletes those folders during an operation, so holding them changes nothing
# it does; folders below the root are held per call only (the engine makes and removes working folders there).
_operations = contextvars.ContextVar("pm62_windows_fs_operations", default=None)


class _OperationHold:
    """One operation's held folders: {path: checked as private}, for its own thread and only while it runs."""

    def __init__(self, root, outer):
        self.chain = {str(root), *(str(parent) for parent in root.parents)}
        self.thread = threading.get_ident()
        self.live = True
        self.held = {}
        self.serials = {}       # drive -> the volume serial every object checked in this operation is on
        self.stack = contextlib.ExitStack()
        self.outer = outer


def _live_operations():
    """The holds of the operations running on this thread, innermost first. A copied context that another thread
    runs, or that outlives its operation, gets none: entries are never reused across threads or after the hold."""
    hold, ident = _operations.get(), threading.get_ident()
    while hold is not None:
        if hold.live and hold.thread == ident:
            yield hold
        hold = hold.outer


def _source_digest():
    """The digest of this module's source, so only copies with the same checks share the process verdicts."""
    try:
        with open(__file__, "rb") as stream:
            return hashlib.sha256(stream.read()).hexdigest()[:32]
    except (NameError, OSError, TypeError, ValueError):
        return None


def _process_verdicts():
    """7.8.0 Windows build: what this process has verified and cannot have changed since, shared by every copy of
    this module with the same source (the engine loads a fresh copy for each operation).
    volumes: drive root -> serial of a fixed local NTFS volume (re-checked when a checked object is elsewhere).
    system: folder -> (drive root, volume serial), for admitted folders only administrators can change (from the
    drive root down); used only while that drive is still verified as that volume.
    sids: SID bytes -> the text Windows gave for them (a fixed function of the bytes)."""
    digest = _source_digest()
    key = "_pm_windows_fs_process_" + digest if digest else None
    state = sys.modules.get(key) if key else None
    if state is None:
        state = types.ModuleType(key or "_pm_windows_fs_process")
        state.volumes, state.system, state.sids = {}, {}, {}
        if key:
            state = sys.modules.setdefault(key, state)
    return state


_process = _process_verdicts()
_api_instance = None
_READ = 0x80000000
_WRITE = 0x40000000
_CONTROL = 0x00020000
_ATTRIBUTES = 0x80
_DIRECTORY = 0x10
_REPARSE = 0x400
_BACKUP = 0x02000000
_NO_REPARSE = 0x00200000
_WRITE_THROUGH = 0x80000000
_INVALID = C.c_void_p(-1).value
_RESERVED = re.compile(r"^(CON|PRN|AUX|NUL|CLOCK\$|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)", re.I)
_INHERITED_ACE = 0x10
_TRUSTED_INSTALLER = (
    "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"
)
# 7.8.0 Windows build: SYSTEM, local administrators and TrustedInstaller. A folder they own, where nobody else may
# write, delete, rename, re-permission or change attributes (the ancestor mask below plus FILE_WRITE_DATA), can only
# be changed by an administrator, who could change this module too; such a folder at the start of a path (the drive
# root, C:\Users) is checked once per process.
_ADMINISTRATION = frozenset({"S-1-5-18", "S-1-5-32-544", _TRUSTED_INSTALLER})
_ADMIN_ONLY_MASK = 0x500D0150 | 0x2
_SYSTEM_LIMIT = 256
_SID_LIMIT = 4096


class _SecurityAttributes(C.Structure):
    _fields_ = [("length", C.c_uint32), ("descriptor", C.c_void_p),
                ("inherit", C.c_int32)]


class _FileTime(C.Structure):
    _fields_ = [("low", C.c_uint32), ("high", C.c_uint32)]


class _FileInfo(C.Structure):
    _fields_ = [
        ("attributes", C.c_uint32), ("created", _FileTime),
        ("accessed", _FileTime), ("written", _FileTime),
        ("volume", C.c_uint32), ("size_high", C.c_uint32),
        ("size_low", C.c_uint32), ("links", C.c_uint32),
        ("index_high", C.c_uint32), ("index_low", C.c_uint32),
    ]


class _SidAndAttributes(C.Structure):
    _fields_ = [("sid", C.c_void_p), ("attributes", C.c_uint32)]


class _AclSize(C.Structure):
    _fields_ = [("count", C.c_uint32), ("used", C.c_uint32),
                ("free", C.c_uint32)]


class _AceHeader(C.Structure):
    _fields_ = [("type", C.c_ubyte), ("flags", C.c_ubyte),
                ("size", C.c_uint16)]


class _Api:
    def __init__(self):
        if os.name != "nt":
            raise WindowsStorageError("The Windows backend requires native Windows.")
        self.k = C.WinDLL("kernel32", use_last_error=True)
        self.a = C.WinDLL("advapi32", use_last_error=True)
        P, U, B, S = C.c_void_p, C.c_uint32, C.c_int32, C.c_wchar_p
        specs = [
            (self.k, "CreateFileW", [S, U, U, P, U, U, P], P),
            (self.k, "CloseHandle", [P], B),
            (self.k, "FlushFileBuffers", [P], B),
            (self.k, "GetFileInformationByHandle", [P, C.POINTER(_FileInfo)], B),
            (self.k, "GetFileInformationByHandleEx", [P, U, P, U], B),
            (self.k, "GetFileAttributesW", [S], U),
            (self.k, "GetVolumePathNameW", [S, S, U], B),
            (self.k, "GetVolumeInformationW",
             [S, S, U, C.POINTER(U), C.POINTER(U), C.POINTER(U), S, U], B),
            (self.k, "GetDriveTypeW", [S], U),
            (self.k, "CreateDirectoryW", [S, P], B),
            (self.k, "CreateHardLinkW", [S, S, P], B),
            (self.k, "MoveFileExW", [S, S, U], B),
            (self.k, "DeleteFileW", [S], B),
            (self.k, "GetCurrentProcess", [], P),
            (self.k, "GetCurrentThread", [], P),
            (self.k, "LocalFree", [P], P),
            (self.a, "OpenProcessToken", [P, U, C.POINTER(P)], B),
            (self.a, "OpenThreadToken", [P, U, B, C.POINTER(P)], B),
            (self.a, "GetTokenInformation", [P, U, P, U, C.POINTER(U)], B),
            (self.a, "ConvertSidToStringSidW", [P, C.POINTER(P)], B),
            (self.a, "ConvertStringSecurityDescriptorToSecurityDescriptorW",
             [S, U, C.POINTER(P), C.POINTER(U)], B),
            (self.a, "GetSecurityInfo",
             [P, U, U, C.POINTER(P), P, C.POINTER(P), P, C.POINTER(P)], U),
            (self.a, "GetAclInformation", [P, P, U, U], B),
            (self.a, "GetAce", [P, U, C.POINTER(P)], B),
            (self.a, "LookupAccountSidW", [S, P, P, C.POINTER(U), P, C.POINTER(U), C.POINTER(U)], B),
            (self.k, "GetComputerNameW", [P, C.POINTER(U)], B),
            (self.a, "GetSecurityDescriptorDacl", [P, C.POINTER(B), C.POINTER(P), C.POINTER(B)], B),
            (self.a, "SetNamedSecurityInfoW", [S, U, U, P, P, P, P], U),
        ]
        for library, name, arguments, result in specs:
            function = getattr(library, name)
            function.argtypes, function.restype = arguments, result
        token = P()
        if self.a.OpenThreadToken(self.k.GetCurrentThread(), 8, True, C.byref(token)):
            self.k.CloseHandle(token)
            raise WindowsStorageError("Impersonated storage callers are outside this profile.")
        if C.get_last_error() != 1008:  # ERROR_NO_TOKEN: the process identity applies.
            raise C.WinError(C.get_last_error())
        self.check(self.a.OpenProcessToken(self.k.GetCurrentProcess(), 8, C.byref(token)))
        try:
            size = U()
            self.a.GetTokenInformation(token, 1, None, 0, C.byref(size))
            if not size.value or size.value > 65536:
                raise WindowsStorageError("Unable to inspect the current token.")
            data = C.create_string_buffer(size.value)
            self.check(self.a.GetTokenInformation(token, 1, data, size, C.byref(size)))
            self.sid = self.sid_text(C.cast(data, C.POINTER(_SidAndAttributes)).contents.sid)
        finally:
            self.k.CloseHandle(token)
        self.trusted = {self.sid, "S-1-5-18", "S-1-5-32-544"}

    @staticmethod
    def check(ok):
        if not ok:
            raise C.WinError(C.get_last_error())

    def sid_text(self, sid, limit=None):
        """The SID's text as Windows writes it. 7.8.0 Windows build: Windows converts each distinct SID once per
        process; after that its exact bytes find the same text (the text is a fixed function of the bytes). Bytes
        that do not look like a SID (or would run past `limit`) always go to Windows, which refuses them as before."""
        raw = _sid_bytes(sid, limit)
        if raw is not None:
            text = _process.sids.get(raw)
            if text is not None:
                return text
        result = C.c_void_p()
        self.check(self.a.ConvertSidToStringSidW(sid, C.byref(result)))
        try:
            text = C.wstring_at(result)
        finally:
            self.k.LocalFree(result)
        if raw is not None and len(_process.sids) < _SID_LIMIT:
            _process.sids[raw] = text
        return text

    def account(self, pointer):
        """(domain, name) of a SID, or None when Windows cannot name it (W23/W25)."""
        name, domain = C.create_unicode_buffer(256), C.create_unicode_buffer(256)
        name_size, domain_size, use = C.c_uint32(256), C.c_uint32(256), C.c_uint32()
        if not self.a.LookupAccountSidW(None, pointer, name, C.byref(name_size), domain,
                                        C.byref(domain_size), C.byref(use)):
            return None
        return domain.value, name.value

    def computer(self):
        if getattr(self, "_computer", None) is None:
            buffer, size = C.create_unicode_buffer(64), C.c_uint32(64)
            self._computer = buffer.value if self.k.GetComputerNameW(buffer, C.byref(size)) else ""
        return self._computer

    def describe(self, sid, pointer):
        account = self.account(pointer) if pointer else None
        if account is None:
            return "an account that no longer exists (" + sid + ")"
        domain, name = account
        if not domain or domain.upper() in {"BUILTIN", "NT AUTHORITY"}:
            return '"' + name + '"'
        return '"' + domain + "\\" + name + '"'

    def codex_sandbox(self, sid, pointer):
        if sid in _codex_capability_sids():
            _codex_admitted.add("Codex sandbox (" + sid + ")")
            return True
        account = self.account(pointer)
        if (account and account[1].lower() in _CODEX_ACCOUNTS and self.computer()
                and account[0].lower() == self.computer().lower()):
            _codex_admitted.add(account[0] + "\\" + account[1])
            return True
        return False

    def private_repairable(self, handle):
        """W25b: True when this folder is ours and every wider grant on it is only INHERITED.

        Codex's sandbox (and a folder straight under C:\\) gives the project root inheritable
        grants; a notebook folder created without private security picks them up and then
        fails the private check. Explicit grants someone added on purpose are never removed."""
        owner, acl, descriptor = C.c_void_p(), C.c_void_p(), C.c_void_p()
        error = self.a.GetSecurityInfo(handle, 1, 5, C.byref(owner), None,
                                       C.byref(acl), None, C.byref(descriptor))
        if error:
            raise C.WinError(error)
        try:
            if self.sid_text(owner) not in self.trusted or not acl.value:
                return False
            size = _AclSize()
            self.check(self.a.GetAclInformation(acl, C.byref(size), C.sizeof(size), 2))
            if size.count > 1024:
                return False
            for index in range(size.count):
                ace = C.c_void_p()
                self.check(self.a.GetAce(acl, index, C.byref(ace)))
                header = C.cast(ace, C.POINTER(_AceHeader)).contents
                if header.flags & 8 or header.type == 1:
                    continue
                if header.type != 0 or header.size < 16:
                    return False
                mask = C.c_uint32.from_address(ace.value + 4).value
                sid = self.sid_text(ace.value + 8, header.size - 8)
                if sid == "S-1-3-4":
                    sid = self.sid
                if mask and sid not in self.trusted and not header.flags & _INHERITED_ACE:
                    return False
            return True
        finally:
            self.k.LocalFree(descriptor)

    def protect(self, path):
        """Give a folder the same private, protected permissions Project Memory creates it with."""
        descriptor, size = C.c_void_p(), C.c_uint32()
        sddl = "D:P"
        for sid in (self.sid, "SY", "BA"):
            sddl += "(A;OICI;FA;;;" + sid + ")"
        self.check(self.a.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            sddl, 1, C.byref(descriptor), C.byref(size)))
        try:
            present, dacl, defaulted = C.c_int32(), C.c_void_p(), C.c_int32()
            self.check(self.a.GetSecurityDescriptorDacl(descriptor, C.byref(present), C.byref(dacl),
                                                        C.byref(defaulted)))
            # DACL | PROTECTED_DACL; by name, so Windows also refreshes what the files inside inherit.
            error = self.a.SetNamedSecurityInfoW(str(path), 1, 0x80000004, None, None, dacl, None)
            if error:
                raise C.WinError(error)
        finally:
            self.k.LocalFree(descriptor)

    @contextlib.contextmanager
    def security_attributes(self):
        descriptor, size = C.c_void_p(), C.c_uint32()
        sddl = "O:" + self.sid + "D:P"
        for sid in (self.sid, "SY", "BA"):
            sddl += "(A;OICI;FA;;;" + sid + ")"
        self.check(self.a.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            sddl, 1, C.byref(descriptor), C.byref(size)))
        try:
            yield _SecurityAttributes(C.sizeof(_SecurityAttributes), descriptor, 0)
        finally:
            self.k.LocalFree(descriptor)

    def inspect(self, handle, *, private, directory=None):
        return self.examine(handle, private=private, directory=directory)[0]

    def examine(self, handle, *, private, directory=None):
        """inspect's checks, unchanged, and what they saw: (identity, is a directory, only administrators can change
        it). The last is True only for an admitted ancestor (not private) that SYSTEM, administrators or
        TrustedInstaller own and on which nobody else holds a right in _ADMIN_ONLY_MASK (7.8.0 Windows build)."""
        info = _FileInfo()
        self.check(self.k.GetFileInformationByHandle(handle, C.byref(info)))
        if info.attributes & _REPARSE:
            raise WindowsStorageError("Reparse-mediated storage is not admitted.", reason="reparse")
        if directory is not None and bool(info.attributes & _DIRECTORY) != directory:
            raise WindowsStorageError("Storage object has an unexpected type.")
        if info.attributes & _DIRECTORY:
            case_flags = C.c_uint32()
            self.check(self.k.GetFileInformationByHandleEx(
                handle, 23, C.byref(case_flags), C.sizeof(case_flags)))  # FileCaseSensitiveInfo
            if case_flags.value:
                raise WindowsStorageError("Case-sensitive NTFS directories require a different lock identity policy.",
                                          reason="case_sensitive")
        owner, acl, descriptor = C.c_void_p(), C.c_void_p(), C.c_void_p()
        error = self.a.GetSecurityInfo(handle, 1, 5, C.byref(owner), None,
                                       C.byref(acl), None, C.byref(descriptor))
        if error:
            raise C.WinError(error)
        try:
            owner_sid = self.sid_text(owner)
            trusted = self.trusted if private else self.trusted | {_TRUSTED_INSTALLER}
            if owner_sid not in trusted or not acl.value:
                raise WindowsStorageError("Storage owner or DACL is not admitted.",
                                          reason="owner" if owner_sid not in trusted else "dacl_unsupported",
                                          principal=self.describe(owner_sid, owner.value) if owner_sid not in trusted else None)
            admin_only = not private and owner_sid in _ADMINISTRATION
            size = _AclSize()
            self.check(self.a.GetAclInformation(acl, C.byref(size), C.sizeof(size), 2))
            if size.count > 1024:
                raise WindowsStorageError("Storage DACL exceeds the inspection bound.", reason="dacl_unsupported")
            for index in range(size.count):
                ace = C.c_void_p()
                self.check(self.a.GetAce(acl, index, C.byref(ace)))
                header = C.cast(ace, C.POINTER(_AceHeader)).contents
                if header.flags & 8:  # INHERIT_ONLY does not grant this object access.
                    continue
                if header.type == 1:  # A deny cannot expand access.
                    continue
                if header.type != 0 or header.size < 16:
                    raise WindowsStorageError("Unsupported storage DACL entry.", reason="dacl_unsupported")
                mask = C.c_uint32.from_address(ace.value + 4).value
                sid = self.sid_text(ace.value + 8, header.size - 8)
                if sid == "S-1-3-4":  # OWNER RIGHTS
                    sid = owner_sid
                if mask & _ADMIN_ONLY_MASK and sid not in _ADMINISTRATION:
                    admin_only = False
                # Ancestors may permit read or creating unrelated children.
                # They must not permit an untrusted principal to replace,
                # redirect, delete, or change permissions of our path.
                dangerous = mask if private else mask & 0x500D0150
                if dangerous and sid not in trusted:
                    if not private and self.codex_sandbox(sid, ace.value + 8):
                        continue
                    raise WindowsStorageError("Storage grants access to an untrusted principal.",
                                              reason="untrusted_principal",
                                              principal=self.describe(sid, ace.value + 8))
        finally:
            self.k.LocalFree(descriptor)
        return ((info.volume, info.index_high, info.index_low,
                 info.size_high, info.size_low, info.written.high,
                 info.written.low, info.links),
                bool(info.attributes & _DIRECTORY), admin_only)


def _api():
    global _api_instance
    if _api_instance is None:
        _api_instance = _Api()
    return _api_instance


def _tick():
    current = _scope.get()
    if current and current[1]:
        current[1]()


def retry_pause(delay):
    current = _scope.get()
    if current and current[1]:
        delay = min(delay, max(0, current[1]()))
    time.sleep(delay)
    _tick()


def _fault(name, **details):
    current = _scope.get()
    if current and current[2]:
        current[2](name, **details)


def _path(path):
    text = os.fspath(path)
    drive, tail = ntpath.splitdrive(text)
    if (not re.fullmatch(r"[A-Za-z]:", drive) or not tail.startswith(("\\", "/"))
            or "\x00" in text):
        raise WindowsStorageError("Only absolute local drive paths are admitted.", reason="path_form")
    for component in re.split(r"[\\/]", tail):
        if not component:
            continue
        if (component in {".", ".."} or component.endswith((".", " "))
                or ":" in component or _RESERVED.match(component)):
            raise WindowsStorageError("Ambiguous device, stream or path component.", reason="path_form")
    return Path(ntpath.normpath(text))


def _sid_bytes(sid, limit=None):
    """A SID's exact bytes (revision 1, at most 15 sub-authorities, within `limit`), or None."""
    address = sid.value if isinstance(sid, C.c_void_p) else sid
    if not address:
        return None
    head = C.string_at(address, 8)
    size = 8 + 4 * head[1]
    if head[0] != 1 or head[1] > 15 or (limit is not None and size > limit):
        return None
    return C.string_at(address, size)


def _drive(path):
    """The drive root of an admitted path (_path allows only X:\\... paths)."""
    return str(path)[0].upper() + ":\\"


def _volume(path):
    # 7.8.0 Windows build: a drive is checked once per process. Every object checked afterwards (the one acted on
    # always is) must be on the volume found here (_same_volume), so another disk given this drive letter later is
    # refused once and checked afresh, as is a path whose folders lead off this volume.
    drive = _drive(path)
    known = _process.volumes.get(drive)
    if known is not None:
        return known
    api = _api()
    root, filesystem = C.create_unicode_buffer(32768), C.create_unicode_buffer(64)
    serial, maximum, flags = C.c_uint32(), C.c_uint32(), C.c_uint32()
    api.check(api.k.GetVolumePathNameW(str(path), root, len(root)))
    if api.k.GetDriveTypeW(root.value) != 3:
        raise WindowsStorageError("Only fixed local storage is admitted.", reason="not_fixed")
    api.check(api.k.GetVolumeInformationW(root.value, None, 0, C.byref(serial),
              C.byref(maximum), C.byref(flags), filesystem, len(filesystem)))
    if filesystem.value.upper() != "NTFS":
        raise WindowsStorageError("Only the local NTFS profile is admitted.", reason="not_ntfs")
    if root.value.upper() == drive:          # a folder mounted from another volume is never remembered as the drive
        _process.volumes[drive] = serial.value
    return serial.value


def _forget(drive):
    """Drop what this process remembered about a drive (its volume and its system folders)."""
    _process.volumes.pop(drive, None)
    for folder, (owner, _) in list(_process.system.items()):
        if owner == drive:
            _process.system.pop(folder, None)


def _same_volume(path, serial):
    """7.8.0 Windows build: an object just checked is on the volume this process and this operation verified for
    its drive; otherwise the drive letter now leads elsewhere, and what was remembered about it is dropped."""
    drive = _drive(path)
    known = _process.volumes.get(drive)
    pinned = None
    for hold in _live_operations():
        pinned = hold.serials.setdefault(drive, serial)
        break
    if (known is not None and known != serial) or (pinned is not None and pinned != serial):
        _forget(drive)
        raise WindowsStorageError("The storage volume changed while it was in use.", reason="volume_changed",
                                  path=str(path))


def _system(key):
    """True when this folder was admitted in this process, only administrators can change it, and its drive is
    still verified as the volume it was checked on."""
    entry = _process.system.get(key)
    return entry is not None and _process.volumes.get(entry[0]) == entry[1]


def _remember_system(node, verdict):
    """Remember an admitted folder only administrators can change, when the folders above it are such folders
    too (so nobody else can rename or replace it either): the drive root and, below it, C:\\Users."""
    if not (verdict.get("directory") and verdict.get("admin_only")) or len(_process.system) >= _SYSTEM_LIMIT:
        return
    parent = node.parent
    if parent != node and not _system(str(parent)):
        return
    drive = _drive(node)
    if _process.volumes.get(drive) == verdict.get("serial"):
        _process.system[str(node)] = (drive, verdict["serial"])


@contextlib.contextmanager
def operation(root, remaining=None, fault=None):
    """Thread-local deadline/fault routing, never a cached authorization.

    7.8.0 Windows build: also the operation's hold (_OperationHold): the folders on the way to `root` that its
    storage calls check stay open, checked, until it ends; then they are closed and never reused."""
    root = _path(root)
    hold = _OperationHold(root, _operations.get())
    token = _scope.set((root, remaining, fault))
    held = _operations.set(hold)
    try:
        with hold.stack:
            try:
                yield
            finally:
                hold.live = False
    finally:
        _operations.reset(held)
        _scope.reset(token)


@contextlib.contextmanager
def _handle(path, *, writable=False, private=True, directory=None, share=3, verdict=None):
    api = _api()
    access = _CONTROL | _ATTRIBUTES
    if writable:
        access |= _READ | _WRITE
    handle = api.k.CreateFileW(str(path), access, share, None, 3,
                              _BACKUP | _NO_REPARSE, None)
    if handle == _INVALID:
        raise C.WinError(C.get_last_error())
    try:
        try:
            identity, is_directory, admin_only = api.examine(handle, private=private, directory=directory)
            _same_volume(path, identity[0])
        except WindowsStorageError as error:
            if error.path is None:
                error.path = str(path)
            raise
        if verdict is not None:
            verdict.update(directory=is_directory, admin_only=admin_only, serial=identity[0])
        yield handle, identity
    finally:
        # Preserve a primary failure. Successful paths must still observe close
        # failure instead of declaring a handle lifetime they did not establish.
        active_error = sys.exc_info()[0] is not None
        if not api.k.CloseHandle(handle) and not active_error:
            raise C.WinError(C.get_last_error())


def _holds(key, private):
    """True while an enclosing call on this thread holds folder `key` open, checked at least
    as strictly as `private` asks (6.7.1, W32), or (7.8.0 Windows build) while the operation
    running on this thread holds it so."""
    held = _held.get()
    entry = held.get(key) if held else None
    if (entry is not None and entry[1][0] and entry[2] == threading.get_ident()
            and (entry[0] or not private)):
        return True
    for hold in _live_operations():
        checked = hold.held.get(key)
        if checked is not None and (checked or not private):
            return True
    return False


def _check_folder(stack, node, *, private, directory):
    """Open and check one folder of a walk; True when this call holds it (in `stack`), False when the operation
    running on this thread now holds it (7.8.0 Windows build: a folder on the way to its root, held until it ends).
    An admitted folder only administrators can change is also remembered for the process (_remember_system)."""
    key, verdict = str(node), {}
    owner = next((hold for hold in _live_operations() if key in hold.chain), None)
    checked = _handle(node, private=private, directory=directory, verdict=verdict)
    checked.__enter__()
    held = owner is not None and verdict.get("directory")
    (owner.stack if held else stack).push(checked.__exit__)
    if held:
        owner.held[key] = owner.held.get(key, False) or private
    if not private:
        _remember_system(node, verdict)
    return not held


@contextlib.contextmanager
def _holding(added):
    """Offer the folders this call holds open ({path: checked as private}) to the calls nested
    inside it, for exactly as long as it holds them (6.7.1, W32)."""
    if not added:
        yield
        return
    live, thread = [True], threading.get_ident()
    entries = {key: (private, live, thread) for key, private in added.items()}
    token = _held.set({**(_held.get() or {}), **entries})
    try:
        yield
    finally:
        live[0] = False
        _held.reset(token)


@contextlib.contextmanager
def _parents(path, *, private_parent=True):
    path = _path(path)
    if not _holds(str(path.anchor), False):
        _volume(path.anchor)
    added = {}
    with contextlib.ExitStack() as stack:
        for parent in reversed(path.parents):
            _tick()
            private = private_parent and parent == path.parent
            key = str(parent)
            if _holds(key, private):
                continue  # 6.7.1 (W32): held open and checked by an enclosing call (7.8.0: or this operation).
            if not private and _system(key):
                continue  # 7.8.0 Windows build: only administrators can change it; checked once in this process.
            if _check_folder(stack, parent, private=private, directory=True):
                added[key] = private
        with _holding(added):
            yield path


def validate_private(path, *, directory=None):
    with _parents(path, private_parent=False) as target:
        with _handle(target, directory=directory) as (_, identity):
            return identity


@contextlib.contextmanager
def _prefix(path):
    """validate_prefix, keeping the existing components open until the caller's block ends.

    6.7.1 (W32): a component followed by an existing child is a folder; those are offered to
    the nested calls, which then need not open and check them again."""
    target = _path(path)
    if not _holds(str(target.anchor), False):
        _volume(target.anchor)
    added, previous = {}, None
    with contextlib.ExitStack() as stack:
        for node in [*reversed(target.parents), target]:
            key = str(node)
            if _holds(key, False) or (node != target and _system(key)):
                previous = None   # 7.8.0 Windows build: _system folders are checked once per process
                continue
            try:
                held_here = _check_folder(stack, node, private=False, directory=None)
            except OSError as error:
                if getattr(error, "winerror", None) in (2, 3):
                    break
                raise
            if previous is not None:
                added[previous] = False
            previous = key if held_here else None
        with _holding(added):
            yield target


def validate_prefix(path):
    """Inspect existing components before resolve/stat can traverse a reparse point."""
    with _prefix(path) as target:
        return target


@contextlib.contextmanager
def pinned_directory(path, *, private=True):
    """Keep the admitted ancestor objects immovable throughout a caller's I/O."""
    with _parents(path, private_parent=False) as target:
        if _holds(str(target), private):
            yield target  # 6.7.1 (W32): an enclosing call already holds it, checked as strictly.
            return
        with contextlib.ExitStack() as stack:
            # 7.8.0 Windows build: a folder on the way to the operation's root stays pinned until the operation ends.
            if _check_folder(stack, target, private=private, directory=True):
                stack.enter_context(_holding({str(target): private}))
            yield target


def scope_anchor():
    """6.7.1 (W32): the folder every publication in this operation is flushed up to, or None
    outside an operation."""
    current = _scope.get()
    return current[0].parent if current else None


def _inspect(handle, path, *, private, directory):
    """_Api.inspect of an object this module opened by path, which must be on the volume verified for its drive
    (7.8.0 Windows build: _same_volume)."""
    identity = _api().inspect(handle, private=private, directory=directory)
    _same_volume(path, identity[0])
    return identity


def open_existing_fd(path, *, writable=False, private=True, share_write=True):
    """Return an owned CRT descriptor, with no delete sharing."""
    import msvcrt
    target = _path(path)
    with _parents(target, private_parent=private):
        access = _READ | _CONTROL | (_WRITE if writable else 0)
        handle = _api().k.CreateFileW(str(target), access, 3 if share_write else 1, None, 3,
                                      _NO_REPARSE, None)
        if handle == _INVALID:
            raise C.WinError(C.get_last_error())
        try:
            _inspect(handle, target, private=private, directory=False)
            return msvcrt.open_osfhandle(
                handle, (os.O_RDWR if writable else os.O_RDONLY) | os.O_BINARY)
        except BaseException:
            _api().k.CloseHandle(handle)
            raise


def open_lock(path):
    """Create an empty private lock or inspect the existing object without truncation."""
    import msvcrt
    target = _path(path)
    private_directory(target.parent)
    with _parents(target):
        with _api().security_attributes() as security:
            handle = _api().k.CreateFileW(str(target), _READ | _WRITE | _CONTROL,
                3, C.byref(security), 4, _NO_REPARSE, None)  # OPEN_ALWAYS
        if handle == _INVALID:
            raise C.WinError(C.get_last_error())
        if C.get_last_error() != 183:            # 7.3.0 Windows build (W27): the lock file was made just now
            _changed(target.parent)
        try:
            identity = _inspect(handle, target, private=True, directory=False)
            if identity[-1] != 1:
                raise WindowsStorageError("A storage lock must not have hard-link aliases.")
            descriptor = msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY)
        except BaseException:
            _api().k.CloseHandle(handle)
            raise
    return os.fdopen(descriptor, "r+b")


def read_bytes(path, maximum, *, private=False):
    with pinned_directory(_path(path).parent, private=private):
        descriptor = open_existing_fd(path, private=private, share_write=False)
        with os.fdopen(descriptor, "rb") as stream:
            before = os.fstat(stream.fileno())
            if before.st_size > maximum:
                raise WindowsStorageError("Source exceeds its declared size bound.")
            raw = stream.read(maximum + 1)
            after = os.fstat(stream.fileno())
            signature = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
            if len(raw) != after.st_size or len(raw) > maximum or signature(before) != signature(after):
                raise WindowsStorageError("Source changed during the held read.")
            return raw, list(signature(after))


def sync_directory(path):
    record = _flushed.get()
    if record is not None and str(_path(path)) in record:
        return  # 7.3.0 Windows build (W27): flushed in this batch and unchanged since
    with _parents(path, private_parent=False) as target:
        with _handle(target, writable=True, private=False, directory=True) as (handle, _):
            _tick()
            _fault("win_before_directory_flush", path=str(target))
            _api().check(_api().k.FlushFileBuffers(handle))
            _fault("win_directory_flushed", path=str(target))
    if record is not None:
        record.add(str(target))


def sync_chain(path, anchor):
    path, anchor = _path(path), _path(anchor)
    if path != anchor and anchor not in path.parents:
        raise WindowsStorageError("Durability chain escapes its declared anchor.")
    # 6.7.1 (W32): the chain's folders are opened and checked once, then each is flushed.
    with _parents(path, private_parent=False):
        while True:
            sync_directory(path)
            if path == anchor:
                return
            path = path.parent


def private_directory(path):
    """Create each missing edge with private security before any data is written."""
    # 6.7.1 (W32): the existing folders stay open, checked once, for the whole call.
    with _prefix(path) as path:
        missing, existing = [], path
        while not existing.exists():
            missing.append(existing)
            existing = existing.parent
        # Admission and parent write capability precede the first creation.
        with _parents(existing, private_parent=False):
            with _handle(existing, writable=True, private=False, directory=True):
                pass
            for node in reversed(missing):
                with _parents(node, private_parent=False):
                    with _api().security_attributes() as security:
                        _tick()
                        if not _api().k.CreateDirectoryW(str(node), C.byref(security)):
                            error = C.get_last_error()
                            if error != 183:
                                raise C.WinError(error)
                        _changed(node.parent)  # 7.3.0 Windows build (W27)
                    validate_private(node, directory=True)
                    _fault("win_directory_created", path=str(node))
                    sync_directory(node)
                    sync_directory(node.parent)
            try:
                validate_private(path, directory=True)
            except WindowsStorageError as error:
                # 6.7.0 Windows build 2 (W25b): an existing folder of ours that only INHERITED wider
                # access (a project Codex works in, or one straight under C:\\) is made private
                # again, exactly as if Project Memory had created it. Anything else still refuses.
                if error.reason != "untrusted_principal" or missing or not _protect_inherited(path):
                    raise
                validate_private(path, directory=True)
    return path


_private_repairs = []


def private_repairs():
    """Folders this process made private again (W25b), for diagnostics."""
    return list(_private_repairs)


def _protect_inherited(path):
    api = _api()
    with _parents(path, private_parent=False):
        handle = api.k.CreateFileW(str(path), _CONTROL | _ATTRIBUTES, 3, None, 3,
                                   _BACKUP | _NO_REPARSE, None)
        if handle == _INVALID:
            raise C.WinError(C.get_last_error())
        try:
            info = _FileInfo()
            api.check(api.k.GetFileInformationByHandle(handle, C.byref(info)))
            if info.attributes & _REPARSE or not info.attributes & _DIRECTORY:
                return False
            if not api.private_repairable(handle):
                return False
        finally:
            api.k.CloseHandle(handle)
        _tick()
        _fault("win_before_private_repair", path=str(path))
        api.protect(path)
        _changed(path, _path(path).parent)  # 7.3.0 Windows build (W27)
        _private_repairs.append(str(path))
    return True


def private_temp(directory, *, prefix=".pm-", suffix=".tmp"):
    directory = private_directory(directory)
    path = directory / (prefix + uuid.uuid4().hex + suffix)
    return create_private_fd(path), str(path)


def create_private_fd(path):
    import msvcrt
    path = _path(path)
    with _parents(path):
        with _api().security_attributes() as security:
            handle = _api().k.CreateFileW(str(path), _READ | _WRITE | _CONTROL,
                3, C.byref(security), 1, _NO_REPARSE | _WRITE_THROUGH, None)
        if handle == _INVALID:
            raise C.WinError(C.get_last_error())
        _changed(path.parent)  # 7.3.0 Windows build (W27)
        try:
            _inspect(handle, path, private=True, directory=False)
            descriptor = msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY)
        except BaseException:
            _api().k.CloseHandle(handle)
            raise
    return descriptor


def sync_file(path):
    with _parents(path) as target:
        with _handle(target, writable=True, directory=False) as (handle, identity):
            _tick()
            _api().check(_api().k.FlushFileBuffers(handle))
            _fault("win_file_flushed", path=str(target))
            return identity


def ensure_durable(path, anchor):
    with _parents(path):  # 6.7.1 (W32): one check of the folders for both steps.
        identity = sync_file(path)
        sync_chain(_path(path).parent, anchor)
    return identity


def publication_anchor(path):
    parent = _path(path).parent
    current = _scope.get()
    if current:
        anchor = current[0].parent
        if parent == anchor or anchor in parent.parents:
            return anchor
        raise WindowsStorageError("Publication escapes the declared storage anchor.")
    # Standalone helper callers must provide an already provisioned parent.
    # private_directory persists every additional edge it creates below it.
    return parent


def publish(stage, destination, *, exclusive=False, purpose="artifact", stage_synced=False):
    """Publish an already-complete private stage; no copying/overwrite fallback.

    stage_synced (6.7.1, W32): the caller flushed the stage's bytes itself after its last
    write (write_bytes and copy_file do), so the stage is checked here but not flushed again."""
    source, target = _path(stage), _path(destination)
    publication = "not_published"
    try:
        with _parents(source), _parents(target):
            before = (validate_private(source, directory=False) if stage_synced
                      else sync_file(source))
            if _volume(source.parent) != _volume(target.parent):
                raise OSError(errno.EXDEV, "Publication must remain on one volume")
            old_target = (validate_private(target, directory=False)
                          if target.exists() else None)
            _tick()
            _fault("win_before_publication", source=str(source), destination=str(target))
            if validate_private(source, directory=False) != before:
                raise WindowsStorageError("Publication stage changed.")
            publication = "unknown"
            if exclusive:
                if not _api().k.CreateHardLinkW(str(target), str(source), None):
                    error = C.get_last_error()
                    if error in (80, 183):
                        raise FileExistsError(errno.EEXIST, "Immutable destination exists", str(target))
                    raise C.WinError(error)
            else:
                if not _api().k.MoveFileExW(str(source), str(target), 1 | 8):
                    error = C.get_last_error()
                    # A retry requires fresh evidence of the unchanged two
                    # namespace objects under the same protected parents.
                    unchanged = False
                    if error in (5, 32, 33):
                        try:
                            unchanged = (validate_private(source, directory=False) == before
                                and (validate_private(target, directory=False)
                                     if target.exists() else None) == old_target)
                        except OSError:
                            pass
                    if unchanged:
                        publication = "not_published"
                    raise C.WinError(error)
            _changed(target.parent, *(() if exclusive else (source.parent,)))  # 7.3.0 Windows build (W27)
            _fault("win_namespace_published", path=str(target), purpose=purpose)
            after = sync_file(target)
            if after[:3] != before[:3]:
                raise WindowsStorageError("Published file identity changed.")
            sync_directory(target.parent)
            if source.parent != target.parent:
                sync_directory(source.parent)
            anchor = publication_anchor(target)
            if target.parent != anchor:
                # 6.7.1 (W32): target.parent was flushed just above; the chain goes on from its parent.
                sync_chain(target.parent.parent, anchor)
            publication = "durable"
            _fault("win_publication_durable", path=str(target), purpose=purpose)
            return {"publication": publication, "identity": after}
    except FileExistsError:
        raise
    except Exception as error:
        if isinstance(error, WindowsStorageError):
            error.publication, error.purpose = publication, purpose
            raise
        raise WindowsStorageError(str(error), publication=publication,
                                  purpose=purpose,
                                  native_error=getattr(error, "winerror", None)) from error


def write_bytes(path, content, *, exclusive=False, purpose="artifact", before_publish=None):
    target = _path(path)
    with _prefix(target.parent):  # 6.7.1 (W32): one walk of the existing folders per save.
        private_directory(target.parent)
        with pinned_directory(target.parent):
            return _write_bytes(target, content, exclusive=exclusive, purpose=purpose,
                                before_publish=before_publish)


def _write_bytes(target, content, *, exclusive, purpose, before_publish=None):
    descriptor, stage = private_temp(target.parent, prefix="." + target.name + ".")
    try:
        with os.fdopen(descriptor, "wb") as stream:
            descriptor = None
            if stream.write(content) != len(content):
                raise OSError("Short private stage write")
            stream.flush()
            os.fsync(stream.fileno())
        if before_publish:
            before_publish()
        return publish(stage, target, exclusive=exclusive, purpose=purpose, stage_synced=True)
    finally:
        if descriptor is not None:
            os.close(descriptor)
        # A cleanup failure must never erase a known publication or its primary
        # error. Scratch remains visible to the existing bounded ingress checks.
        try:
            if os.path.exists(stage):
                os.unlink(stage)
                _changed(Path(stage).parent)  # 7.3.0 Windows build (W27)
        except OSError:
            pass


def copy_file(source, destination, *, exclusive=False, before_publish=None):
    source, target = _path(source), _path(destination)
    with _prefix(target.parent):  # 6.7.1 (W32): one walk of the existing folders per copy.
        private_directory(target.parent)
        return _copy_file(source, target, exclusive=exclusive, before_publish=before_publish)


def _copy_file(source, target, *, exclusive, before_publish):
    with pinned_directory(source.parent, private=False), pinned_directory(target.parent):
        fd, stage = private_temp(target.parent, prefix="." + target.name + ".")
        try:
            source_fd = open_existing_fd(source, private=False, share_write=False)
            with os.fdopen(source_fd, "rb") as src, os.fdopen(fd, "wb") as dst:
                fd = None
                before = os.fstat(src.fileno())
                while True:
                    _tick()
                    block = src.read(1024 * 1024)
                    if not block:
                        break
                    if dst.write(block) != len(block):
                        raise OSError("Short private copy write")
                after = os.fstat(src.fileno())
                if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
                        after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
                    raise WindowsStorageError("Copy source changed.")
                dst.flush()
                os.fsync(dst.fileno())
            if before_publish:
                before_publish()
            return publish(stage, target, exclusive=exclusive, purpose="copy", stage_synced=True)
        finally:
            if fd is not None:
                os.close(fd)
            try:
                if os.path.exists(stage):
                    os.unlink(stage)
                    _changed(Path(stage).parent)  # 7.3.0 Windows build (W27)
            except OSError:
                pass

def immutable_copy(source, destination):
    """Preserve an original file; a replay must find the same exact bytes."""
    source, target = _path(source), _path(destination)
    try:
        return copy_file(source, target, exclusive=True)
    except FileExistsError:
        with pinned_directory(source.parent, private=False), pinned_directory(target.parent):
            with os.fdopen(open_existing_fd(source, private=False, share_write=False), 'rb') as a, \
                    os.fdopen(open_existing_fd(target, share_write=False), 'rb') as b:
                while True:
                    _tick()
                    left, right = a.read(1024 * 1024), b.read(1024 * 1024)
                    if left != right:
                        raise WindowsStorageError("An immutable preimage conflicts with its source.")
                    if not left:
                        break
        identity = ensure_durable(target, publication_anchor(target))
        return {'publication': 'durable', 'identity': identity}


def unlink_and_sync(path):
    target = _path(path)
    with _parents(target):
        validate_private(target, directory=False)
        _tick()
        _fault("win_before_unlink", path=str(target))
        if not _api().k.DeleteFileW(str(target)):
            raise WindowsStorageError("Pending removal failed.", publication="unknown",
                                      native_error=C.get_last_error(), purpose="archive")
        _changed(target.parent)  # 7.3.0 Windows build (W27)
        _fault("win_after_unlink", path=str(target))
        attributes = _api().k.GetFileAttributesW(str(target))
        error = C.get_last_error() if attributes == 0xFFFFFFFF else 0
        if attributes != 0xFFFFFFFF or error != 2:
            raise WindowsStorageError("Removal is deferred or cannot be established.",
                                      publication="unknown", native_error=error,
                                      purpose="archive")
        sync_directory(target.parent)


def archive(source, destination, anchor):
    """The caller must separately hold authenticated durable-import authority."""
    source, target = _path(source), _path(destination)
    private_directory(target.parent)
    try:
        publish(source, target, exclusive=True, purpose="notice_archive")
    except FileExistsError:
        validate_private(source, directory=False)
        validate_private(target, directory=False)
        if source.read_bytes() != target.read_bytes():
            raise WindowsStorageError("Conflicting immutable archive.")
    ensure_durable(target, anchor)
    unlink_and_sync(source)
    sync_chain(source.parent, anchor)


def artifact_snapshot(path, maximum):
    """Stable Win32 identity on both phases, with a bounded content recheck.

    Python path-stat and CRT fstat can use different Windows identity representations.
    Never compare them across observation phases or discard identity to mask it.
    Existing NTFS, owner, DACL and reparse checks remain in force.
    """
    import msvcrt
    import stat
    target=_path(path)
    with pinned_directory(target.parent, private=False):
        fd=open_existing_fd(target, private=False, share_write=False)
        with os.fdopen(fd,'rb') as stream:
            handle=msvcrt.get_osfhandle(stream.fileno())
            before=_inspect(handle, target, private=False, directory=False)
            info=os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size>maximum:
                raise WindowsStorageError('Only bounded regular artifacts are supported.')
            raw=stream.read(maximum+1)
            after=_inspect(handle, target, private=False, directory=False)
            if before!=after or len(raw)!=info.st_size or len(raw)>maximum:
                raise WindowsStorageError('Artifact changed during the held read.')
            return raw, list(after)
