# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Paired backup/additive-schema phase for the quiesced 6.5 updater.

No host is stopped and no quiescence is inferred here. The installer must verify
its selected package, current callers and exact file plan. Its journal writer is
an internal callable, not user JSON. This phase never restores a database.
"""
from __future__ import annotations
import contextlib
import hashlib
import os
from pathlib import Path
import re
import sqlite3
import stat
from memory_v65_preservation import capture_pair,compare_pairs,inventory,PLANES
from memory_v65_schema import DDL,ensure
from memory_v65_storage import assert_local_storage


def plain(path):
    path=Path(os.path.abspath(path))
    for node in (path,*path.parents):
        if node.is_symlink() or (hasattr(node,'is_junction') and node.is_junction()):
            raise ValueError('Upgrade paths cannot contain links or junctions.')
    return path


def file_sha(path):
    h=hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda:stream.read(1048576),b''):h.update(block)
    return h.hexdigest()


def additive_tables():
    return [re.match(r'CREATE TABLE IF NOT EXISTS ([A-Za-z0-9_]+)',sql.strip()).group(1)
            for sql in DDL if sql.strip().startswith('CREATE TABLE IF NOT EXISTS')]


def validate_feature_schema(conn,*,complete=False):
    """Reject name collisions and unknown extensions before idempotent DDL runs.

    CREATE IF NOT EXISTS alone cannot prove that an existing table has the
    constraints our runtime needs. Build the shipped shape using this SQLite
    runtime; no project rows or feature metadata are copied to the reference.
    """
    query=("SELECT type,name,tbl_name,sql FROM main.sqlite_master "
           "WHERE name GLOB 'pm65_*' OR tbl_name GLOB 'pm65_*' ORDER BY type,name")
    with contextlib.closing(sqlite3.connect(':memory:')) as reference:
        for statement in DDL:reference.execute(statement)
        expected={(r[0],r[1]):tuple(r) for r in reference.execute(query)}
    actual={(r[0],r[1]):tuple(r) for r in conn.execute(query)}
    if any(expected.get(key)!=value for key,value in actual.items()) or (complete and actual!=expected):
        raise ValueError('Unknown or incompatible 6.5 feature schema; preserve it for review.')


class UpgradePair:
    """Hold both write reservations until the outer installer finishes files."""
    def __init__(self,memory,*,quiesced=False,timeout=2):
        if quiesced is not True:raise ValueError('Verified quiesced callers are required.')
        if os.environ.get('MEMORY_DIRECT_IO')!='1':raise ValueError('MEMORY_DIRECT_IO=1 is required.')
        self.memory=plain(memory);self.timeout=timeout;self.connections={}
        self.paths={'durable':self.memory/'memory.sqlite','continuity':self.memory/'runtime/continuity.sqlite'}
        self.stack=None;self.before=None;self.expected_after=None;self.schema_committed=False
        self.fs=None

    def __enter__(self):
        if os.name=='nt':
            import memory_v62_fs as fs
            self.fs=fs
        for path in self.paths.values():
            plain(path);info=path.stat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1:
                raise ValueError('Each store must be one regular, unaliased file.')
            if self.fs:self.fs.validate_private(path)
        assert_local_storage(list(self.paths.values()),windows_validator=self.fs.validate_prefix if self.fs else None)
        self.stack=contextlib.ExitStack()
        try:
            for plane,path in self.paths.items():
                conn=self.stack.enter_context(contextlib.closing(sqlite3.connect(path.as_uri()+'?mode=rw',uri=True,
                    isolation_level=None,timeout=self.timeout)))
                conn.execute('BEGIN IMMEDIATE');self.connections[plane]=conn
            self.before=capture_pair(self.connections)
            if any(s['journal_mode']!='wal' for s in self.before['stores'].values()):
                raise ValueError('Both live stores must remain in WAL mode.')
            return self
        except BaseException:
            self.stack.close();raise

    def __exit__(self,*args):
        # Uncommitted additive changes roll back on close. No store replacement
        # or deletion of a SQLite sidecar is used for failure recovery.
        return self.stack.__exit__(*args)

    def _backup_inventory(self,path,plane):
        with contextlib.closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,isolation_level=None)) as conn:
            conn.execute('BEGIN')
            if conn.execute('PRAGMA integrity_check').fetchone()[0]!='ok':
                raise ValueError('Paired backup integrity check failed.')
            result=inventory(conn,*PLANES[plane])
        # sqlite3.backup creates a standalone file; its journal mode is not a
        # promise about the live WAL connection. All logical content must match.
        result['journal_mode']=self.before['stores'][plane]['journal_mode']
        return result

    def _audit(self,audit):
        audit=plain(audit)
        if not audit.is_dir():raise ValueError('An existing private audit directory is required.')
        if self.fs:self.fs.validate_private(audit,directory=True)
        elif audit.stat().st_mode&0o077:raise ValueError('The audit directory must be private.')
        assert_local_storage([audit],windows_validator=self.fs.validate_prefix if self.fs else None)
        return audit

    def backup(self,audit,journal,write_journal):
        if journal.get('pair_preservation') is not None:
            raise ValueError('Use the exact recorded backup when resuming.')
        audit=self._audit(audit)
        result={'format':1,'before':self.before,'after':None,'backups':{},'schema_committed':False}
        for plane,path in self.paths.items():
            target=plain(audit/(plane+'.sqlite'))
            if target.exists():raise ValueError('An existing audit file cannot be overwritten.')
            if self.fs:self.fs.write_bytes(target,b'')
            else:os.close(os.open(target,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600))
            # Use the engine's bounded, staged online snapshot. Its macOS path
            # handles SQLite builds that retain a WAL header/sidecars in backup
            # destinations. Both live write reservations remain held throughout.
            from memory_db import _sqlite_snapshot
            _sqlite_snapshot(str(path),str(target))
            if self.fs:self.fs.sync_file(target)
            else:
                with target.open('rb') as stream:os.fsync(stream.fileno())
            if self._backup_inventory(target,plane)!=self.before['stores'][plane]:
                raise ValueError('Paired backup logical contents differ.')
            result['backups'][plane]={'path':str(target),'sha256':file_sha(target)}
        # This record is published only once both verified online copies exist.
        # An earlier failure leaves incomplete audit files for inspection.
        journal['pair_preservation']=result;write_journal(journal)
        return result

    def resume(self,audit,journal):
        audit=self._audit(audit);record=journal.get('pair_preservation')
        if type(record) is not dict or record.get('format')!=1 or set(record.get('backups',{}))!=set(PLANES):
            raise ValueError('A complete exact paired backup record is required.')
        original=record['before'];current=self.before
        # Validation is content-bound, not a loose schema/version check.
        compare_pairs(original,original)
        self.before=original
        try:
            for plane,item in record['backups'].items():
                path=plain(item['path'])
                if path!=audit/(plane+'.sqlite') or not path.is_file() or file_sha(path)!=item['sha256']:
                    raise ValueError('The exact paired backup changed or is unavailable.')
                if path.stat().st_nlink!=1:raise ValueError('Paired backups cannot have hard-link aliases.')
                if self.fs:self.fs.validate_private(path)
                elif path.stat().st_mode&0o077:raise ValueError('Paired backups must remain private.')
                if self._backup_inventory(path,plane)!=original['stores'][plane]:
                    raise ValueError('Paired backup logical contents differ.')
            expected=record.get('after')
            if current==original:
                self.schema_committed=False
            elif expected is not None and current==expected:
                compare_pairs(expected,expected);self.schema_committed=True
            else:
                raise ValueError('Memory changed after interruption; preserve newer writes and review recovery.')
            if expected is not None:
                proof=compare_pairs(original,expected,allowed_new_tables={'continuity':additive_tables()})
                if not proof['preserved']:raise ValueError('Recorded schema plan changed existing memory.')
            self.expected_after=expected
        except BaseException:
            self.before=current;raise
        return {'schema_already_committed':self.schema_committed,'memory_restored':False}

    def stage_schema(self,journal,write_journal):
        if journal.get('pair_preservation',{}).get('before')!=self.before:
            raise ValueError('Take or resume the exact paired backup before schema changes.')
        conn=self.connections['continuity']
        validate_feature_schema(conn)
        # Re-run the feature-version guard even when a prior commit survived a
        # lost final receipt. This must be an exact, idempotent verification.
        ensure(conn)
        validate_feature_schema(conn,complete=True)
        after=capture_pair(self.connections)
        proof=compare_pairs(self.before,after,allowed_new_tables={'continuity':additive_tables()})
        if not proof['preserved']:raise ValueError('Additive schema changed existing memory.')
        if self.expected_after is not None and after!=self.expected_after:
            raise ValueError('The recorded additive schema outcome changed.')
        self.expected_after=after
        # Publish the exact post-state BEFORE COMMIT. Resume can distinguish
        # rollback from a commit whose final filesystem receipt was interrupted.
        journal['pair_preservation']['after']=after;write_journal(journal)
        return proof

    def commit_schema(self,journal,write_journal):
        if self.expected_after is None or capture_pair(self.connections)!=self.expected_after:
            raise ValueError('The complete staged schema result must still match.')
        self.connections['continuity'].commit()
        # Retain the durable reservation until the outer journal is finalized.
        # Reacquire continuity and verify the small commit boundary before
        # claiming success; a caller that was not quiesced cannot go unnoticed.
        self.connections['continuity'].execute('BEGIN IMMEDIATE')
        if capture_pair(self.connections)!=self.expected_after:
            raise ValueError('Memory changed at the schema commit boundary; preserve and review.')
        self.schema_committed=True
        journal['pair_preservation']['schema_committed']=True;write_journal(journal)

    def unchanged(self):
        return compare_pairs(self.before,capture_pair(self.connections))
