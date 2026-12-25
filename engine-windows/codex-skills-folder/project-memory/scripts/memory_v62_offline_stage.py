# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Owned offline working stage; no authority, policy or snapshot is cached.

Only Core's private offline WRITE transactions use this prototype. Direct/WAL,
semantic backup construction and observer snapshots remain in the legacy engine.
"""
import contextlib
import ctypes
import errno
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
import time
import uuid
from urllib.parse import quote

# Bound transient image memory. Larger stores and runtimes without deserialize
# retain the original file-backed full check; neither path caches validation.
MAX_CHECK_IMAGE_BYTES = 64 * 1024 * 1024


def _validate_clone(path, timeout):
    """Full quick_check on the exact closed clone, without APFS random reads.

    A bounded private byte image is merely the input to SQLite's integrity
    checker. It is never a writer, an authoritative store, or a retained cache.
    The owned clone remains the bytes subsequently fsynced and published.
    """
    descriptor = _regular_fd(path)
    try:
        identity = _identity(os.fstat(descriptor))
        if (identity[2] <= MAX_CHECK_IMAGE_BYTES
                and hasattr(sqlite3.Connection, 'deserialize')):
            with os.fdopen(os.dup(descriptor), 'rb') as handle:
                image = handle.read(MAX_CHECK_IMAGE_BYTES + 1)
            if (len(image) != identity[2] or len(image) > MAX_CHECK_IMAGE_BYTES
                    or _identity(os.fstat(descriptor)) != identity
                    or _identity(os.stat(path, follow_symlinks=False)) != identity):
                raise OSError('Owned clone changed during integrity read')
            # The clone was admitted as a standalone rollback-journal database.
            # A WAL image must never be made standalone by editing its header.
            if image[:16] != b'SQLite format 3\x00' or image[18:20] != b'\x01\x01':
                raise sqlite3.DatabaseError('Cloned snapshot is not standalone DELETE mode')
            with contextlib.closing(sqlite3.connect(':memory:', timeout=timeout)) as check:
                check.deserialize(image)
                check.execute('PRAGMA query_only=ON')
                if check.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
                    raise sqlite3.DatabaseError('Cloned snapshot failed integrity validation')
                pages = check.execute('PRAGMA page_count').fetchone()[0]
                size = check.execute('PRAGMA page_size').fetchone()[0]
                if pages * size != len(image):
                    raise sqlite3.DatabaseError('Cloned snapshot length does not match its pages')
        else:
            with contextlib.closing(sqlite3.connect(path, timeout=timeout)) as check:
                if check.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
                    raise sqlite3.DatabaseError('Cloned snapshot failed integrity validation')
                if check.execute('PRAGMA journal_mode=DELETE').fetchone()[0].lower() != 'delete':
                    raise sqlite3.DatabaseError('Cloned snapshot is not standalone DELETE mode')
        if (_identity(os.fstat(descriptor)) != identity
                or _identity(os.stat(path, follow_symlinks=False)) != identity):
            raise OSError('Owned clone changed during integrity validation')
    finally:
        os.close(descriptor)


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _path_info(path, fs=None):
    """Compare fresh handle metadata consistently on Windows.

    The native fixture exposed a stat/fstat disagreement after SQLite closed
    its writer. A second verified handle checks the current pathname binding
    using the same metadata representation, retaining every identity field.
    Both handles deny delete sharing; the backend checks owner, DACL and reparse
    state. POSIX retains its existing no-follow pathname observation.
    """
    if os.name != 'nt':
        return os.stat(path, follow_symlinks=False)
    if fs is None:
        raise OSError('A source-bound Windows filesystem backend is required')
    descriptor = fs.open_existing_fd(path)
    try:
        return os.fstat(descriptor)
    finally:
        os.close(descriptor)


def _regular_fd(path, *, writable=False, fs=None):
    if os.name == 'nt':
        if fs is None:
            raise OSError('A source-bound Windows filesystem backend is required')
        descriptor = fs.open_existing_fd(path, writable=writable)
    else:
        descriptor = os.open(path, (os.O_RDWR if writable else os.O_RDONLY)
                             | getattr(os, 'O_NOFOLLOW', 0))
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(os.lstat(path).st_mode):
            raise OSError('Offline stage/source must be a regular nonsymlink file')
        if _identity(info) != _identity(_path_info(path, fs)):
            raise OSError('Offline stage/source identity changed')
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def _clone_fd(source_fd, directory_fd, name):
    """False means capability absent, never an integrity/space/permission error.

The operation itself determines support on the current source volume. No earlier
OS/volume observation grants permission to clone this transaction's database.
"""
    if sys.platform != 'darwin':
        return False
    library = ctypes.CDLL(None, use_errno=True)
    try:
        clone = library.fclonefileat
    except AttributeError:
        return False
    clone.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
    clone.restype = ctypes.c_int
    # CLONE_NOOWNERCOPY: stage retains the creating caller's ownership. Source
    # is a held regular-file descriptor; destination is a private held dirfd.
    if clone(source_fd, directory_fd, os.fsencode(name), 0x0002) == 0:
        return True
    failure = ctypes.get_errno()
    if failure == errno.ENOTSUP:
        return False
    raise OSError(failure, os.strerror(failure))


class OfflineStage:
    def __init__(self, engine, original):
        self.engine = engine
        self.original = str(Path(original).absolute())
        self.parent = str(Path(self.original).parent)
        self.windows_fs = self.engine.L._windows_fs() if os.name == 'nt' else None
        self.windows_pins = contextlib.ExitStack()
        self.windows_directory_pins = contextlib.ExitStack()
        if self.windows_fs is not None:
            self.windows_pins.enter_context(self.windows_fs.pinned_directory(self.parent))
            try:
                self.directory = str(self.windows_fs.private_directory(
                    Path(self.parent) / ('.pm-working-' + uuid.uuid4().hex)))
            except BaseException:
                self.windows_pins.close()
                raise
        else:
            self.directory = tempfile.mkdtemp(prefix='.pm-working-', dir=self.parent)
            os.chmod(self.directory, 0o700)
        self.name = 'working.sqlite'
        self.path = str(Path(self.directory) / self.name)
        self.native_clone = False
        self.original_identity = None
        self.original_mode = 0o600
        self.stage_identity = None
        self.directory_fd = None
        self.parent_fd = None
        self.directory_identity = _identity(os.stat(self.directory, follow_symlinks=False))[:2]
        try:
            if os.name != 'nt':
                flags = os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0) | getattr(os, 'O_NOFOLLOW', 0)
                self.parent_fd = os.open(self.parent, flags)
                self.directory_fd = os.open(self.directory, flags)
            self._check_directory()
            if self.windows_fs is not None:
                self.windows_directory_pins.enter_context(
                    self.windows_fs.pinned_directory(self.directory))
            self._fault('offline_stage_created')
        except BaseException:
            self.cleanup()
            raise

    def _fault(self, name):
        self.engine.fault(name, original_path=self.original, stage_path=self.path,
                          native_clone=self.native_clone)

    @contextlib.contextmanager
    def span(self, phase):
        """Optional disposable diagnostic only; never changes an outcome.

        There is no callback, clock call or accumulated event state by default.
        Callbacks supplied by a diagnostic runner cannot grant storage authority.
        Their errors cannot turn a known commit into a failed product response.
        """
        observer = getattr(self.engine, '_offline_stage_observer', None)
        if not callable(observer):
            yield
            return
        def emit(event):
            try:
                observer({'phase': phase, 'event': event, 'perf_counter': time.perf_counter(),
                          'original_path': self.original, 'stage_path': self.path,
                          'native_clone': self.native_clone})
            except Exception:
                pass
        emit('start')
        try:
            yield
        finally:
            emit('end')

    def _check_directory(self):
        info = os.stat(self.directory, follow_symlinks=False)
        if (not stat.S_ISDIR(info.st_mode)
                or (os.name != 'nt' and (info.st_mode & 0o777) != 0o700)
                or _identity(info)[:2] != self.directory_identity):
            raise OSError('Owned offline staging directory changed')
        if self.windows_fs is not None:
            self.windows_fs.validate_private(self.directory, directory=True)
        if hasattr(os, 'geteuid') and info.st_uid != os.geteuid():
            raise OSError('Owned offline staging directory has another owner')
        if self.directory_fd is not None:
            held = os.fstat(self.directory_fd)
            if _identity(held)[:2] != self.directory_identity:
                raise OSError('Owned offline staging descriptor changed')
            if os.fstat(self.parent_fd).st_dev != held.st_dev:
                raise OSError(errno.EXDEV, 'Offline stage is on another volume')
            current_parent = os.stat(self.parent, follow_symlinks=False)
            if _identity(current_parent)[:2] != _identity(os.fstat(self.parent_fd))[:2]:
                raise OSError('Offline destination parent changed')

    def _check_original(self, source_fd=None):
        self._check_directory()
        if self.original_identity is None:
            if os.path.lexists(self.original):
                raise OSError('New offline original unexpectedly appeared')
        elif _identity(_path_info(self.original, self.windows_fs)) != self.original_identity:
            raise OSError('Offline original changed before publication')
        if source_fd is None:
            self.engine.L._check_offline_copy(self.original)
        else:
            # POSIX record locks are process-owned: opening and closing ANY
            # other descriptor for this inode can drop SQLite's SHARED lock.
            # Borrow the already-held source descriptor throughout its SQLite
            # read transaction; stat sidecars without opening the original.
            if _identity(os.fstat(source_fd)) != self.original_identity:
                raise OSError('Held offline source changed during cloning')
            header = os.pread(source_fd, 20, 0)
            wal_mode = (len(header) == 20 and header[:16] == b'SQLite format 3\x00'
                        and header[18:20] == b'\x02\x02')
            journal_active = any(os.path.exists(self.original + suffix)
                                 and os.path.getsize(self.original + suffix)
                                 for suffix in self.engine.L.JOURNAL_SUFFIXES)
            if wal_mode or journal_active:
                raise self.engine.L.StorageModeError(
                    'UNSAFE_COPY_MODE: WAL/journal state requires direct SQLite access; '
                    'set MEMORY_DIRECT_IO=1 consistently for CLI, hooks and MCP. '
                    'Do not delete sidecars. Copy mode is offline-only.')

    def prepare(self):
        with self.span('working_snapshot'):
            return self._prepare()

    def _prepare(self):
        self._check_directory()
        if os.path.lexists(self.original):
            source_fd = _regular_fd(self.original, fs=self.windows_fs)
            try:
                info = os.fstat(source_fd)
                self.original_identity = _identity(info)
                self.original_mode = info.st_mode & 0o777
                if info.st_size:
                    self.engine.L._check_offline_copy(self.original)
                    if self.directory_fd is not None:
                        uri = 'file:' + quote(self.original, safe='/') + '?mode=ro'
                        with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=self.engine.remaining())) as source:
                            source.execute('BEGIN')
                            # Establish a real SQLite SHARED source lock. BEGIN
                            # alone is deferred and does not lock the source.
                            source.execute('SELECT name FROM sqlite_master LIMIT 1').fetchone()
                            self._check_original(source_fd=source_fd)
                            self._fault('offline_clone_source_locked')
                            with self.span('clone'):
                                self.native_clone = _clone_fd(source_fd, self.directory_fd, self.name)
                            self._check_original(source_fd=source_fd)
                            if _identity(os.fstat(source_fd)) != self.original_identity:
                                raise OSError('Held offline source changed during cloning')
                            if self.native_clone:
                                self._fault('offline_clone_created')
                            source.rollback()
                    if not self.native_clone:
                        # Unsupported cloning retains the coherent SQLite backup
                        # primitive. EXDEV/ENOSPC/permission failures never enter it.
                        with self.span('fallback_snapshot'):
                            self.engine.L._sqlite_snapshot_locked(self.original, self.path)
                    else:
                        with self.span('full_clone_validation'):
                            _validate_clone(self.path, self.engine.remaining())
                    self._check_original()
                else:
                    self._create_empty()
            finally:
                # A separate source descriptor is closed only AFTER SQLite's
                # source transaction closes: POSIX closes can release its locks.
                os.close(source_fd)
        else:
            self._create_empty()
        descriptor = _regular_fd(self.path, writable=os.name=='nt', fs=self.windows_fs)
        try:
            if self.directory_fd is not None and os.fstat(descriptor).st_dev != os.fstat(self.directory_fd).st_dev:
                raise OSError(errno.EXDEV, 'Working snapshot is on another volume')
            if self.windows_fs is not None:
                self.windows_fs.validate_private(self.path, directory=False)
            elif hasattr(os, 'fchmod'):
                os.fchmod(descriptor, 0o600)
            else:
                os.chmod(self.path, 0o600)
            os.fsync(descriptor)
            self.stage_identity = _identity(os.fstat(descriptor))[:2]
        finally:
            os.close(descriptor)
        self.engine.L._check_offline_copy(self.path)
        self._fault('offline_stage_validated')
        return self.path

    def _create_empty(self):
        if self.windows_fs is not None:
            descriptor = self.windows_fs.create_private_fd(self.path)
        elif self.directory_fd is not None:
            descriptor = os.open(self.name, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600,
                                 dir_fd=self.directory_fd)
        else:
            descriptor = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(descriptor)

    def publish(self):
        """Called only after SQLite closes, while app guard and nonce are held."""
        with self.span('stage_publication'):
            return self._publish()

    def _publish(self):
        self._check_original()
        self.engine.L._check_offline_copy(self.path)
        descriptor = _regular_fd(self.path, writable=os.name=='nt', fs=self.windows_fs)
        try:
            if _identity(os.fstat(descriptor))[:2] != self.stage_identity:
                raise OSError('Owned working stage identity changed')
            self._fault('offline_before_stage_fsync')
            if self.windows_fs is not None:
                self.windows_fs.validate_private(self.path, directory=False)
            elif hasattr(os, 'fchmod'):
                os.fchmod(descriptor, self.original_mode)
            else:
                os.chmod(self.path, self.original_mode)
            os.fsync(descriptor)
            self._fault('offline_after_stage_fsync')
            self._check_original()
            self.engine.L.assert_lock_owner(self.original)
            self._fault('offline_before_replace')
            if _identity(_path_info(self.path, self.windows_fs))[:2] != self.stage_identity:
                raise OSError('Owned working stage changed before replacement')
            if self.directory_fd is None:
                # Native Windows uses the unchanged sharing-error retry helper.
                # Its file descriptor must close as well as SQLite's handles.
                os.close(descriptor); descriptor = None
                self.engine.L._replace_with_retry(self.path, self.original)
            else:
                # Same replacement operation, bound to the owned directories.
                # POSIX does not use Windows's sharing-error retry schedule.
                os.replace(self.name, Path(self.original).name,
                           src_dir_fd=self.directory_fd, dst_dir_fd=self.parent_fd)
            self._fault('offline_after_replace')
            self._fault('offline_before_parent_fsync')
            self.engine.L._fsync_parent(self.original)
            self._fault('offline_after_parent_fsync')
        finally:
            if descriptor is not None:
                os.close(descriptor)

    def cleanup(self):
        # Remove only this call's private files; never original live sidecars.
        try:
            self._check_directory()
        except (OSError, FileNotFoundError):
            # An identity mismatch is not permission to delete the replacement.
            pass
        else:
            for suffix in ('', '-wal', '-shm', '-journal'):
                try:
                    if self.directory_fd is not None:
                        os.unlink(self.name + suffix, dir_fd=self.directory_fd)
                    else:
                        os.unlink(self.path + suffix)
                except OSError:
                    pass
            try:
                self.windows_directory_pins.close()
                os.rmdir(self.directory)
            except OSError:
                pass
        finally:
            self.windows_directory_pins.close()
            self.windows_pins.close()
            for name in ('directory_fd', 'parent_fd'):
                descriptor = getattr(self, name, None)
                if descriptor is not None:
                    try:
                        os.close(descriptor)
                    except OSError:
                        pass
                    finally:
                        setattr(self, name, None)
