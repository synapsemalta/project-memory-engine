# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Bounded incremental JSONL reading; returned state contains metadata only."""
from __future__ import annotations
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import stat

MAX_READ_BYTES = 1048576
MAX_HEADER_BYTES = 262144


def timestamp_ms(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.tzinfo is None:
            return None
        return int(parsed.timestamp() * 1000)
    except (ValueError, OverflowError):
        return None


def read_window(path, expected_session, cursor=None, max_bytes=MAX_READ_BYTES):
    """Return complete bounded records and a cursor, never an unbounded transcript.

    Callers must discard raw records after selecting numeric metadata. No text is
    carried in the cursor. Initial reads inspect the header and tail only.
    """
    if type(max_bytes) is not int or not 512 <= max_bytes <= MAX_READ_BYTES:
        raise ValueError('Read budget must be 512 through 1048576 bytes.')
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_CLOEXEC', 0))
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError('transcript_not_regular')
        header = stream.readline(min(MAX_HEADER_BYTES, max_bytes // 2))
        if not header.endswith(b'\n'):
            raise ValueError('session_header_unavailable')
        try:
            meta = json.loads(header)
        except (ValueError, UnicodeError) as error:
            raise ValueError('session_header_invalid') from error
        payload = meta.get('payload') if isinstance(meta, dict) else None
        if (not isinstance(meta, dict) or meta.get('type') != 'session_meta' or not isinstance(payload, dict)
                or payload.get('id') != expected_session):
            raise ValueError('session_mismatch')
        identity = [info.st_dev, info.st_ino, hashlib.sha256(header).hexdigest()]
        budget = max_bytes - len(header)
        valid = (isinstance(cursor, dict) and cursor.get('format') == 1
                 and cursor.get('file_identity') == identity
                 and type(cursor.get('offset')) is int
                 and len(header) <= cursor['offset'] <= info.st_size)
        old = cursor if valid else {}
        start = old.get('offset', max(len(header), info.st_size - budget))
        discarding = old.get('discarding', False) if valid else start > len(header)
        stream.seek(start)
        raw = stream.read(min(budget, max(0, info.st_size-start)))
        consumed = 0
        records = []
        malformed = 0
        skipped_bytes = 0
        if discarding:
            boundary = raw.find(b'\n')
            if boundary < 0:
                consumed = len(raw)
                skipped_bytes += consumed
                raw = b''
            else:
                consumed = boundary + 1
                skipped_bytes += consumed
                raw = raw[consumed:]
                discarding = False
        while raw:
            boundary = raw.find(b'\n')
            if boundary < 0:
                # A complete next read can retry this unfinished line. A line
                # larger than the whole budget is skipped without retaining it.
                if len(raw) == budget and consumed == 0:
                    consumed = len(raw)
                    skipped_bytes += consumed
                    discarding = True
                break
            line = raw[:boundary+1]
            offset = start + consumed
            consumed += len(line)
            raw = raw[boundary+1:]
            try:
                value = json.loads(line)
                if isinstance(value, dict):
                    records.append((offset, value))
                else:
                    malformed += 1
            except (ValueError, UnicodeError):
                malformed += 1
        next_cursor = {'format': 1, 'file_identity': identity,
                       'offset': start+consumed, 'discarding': discarding}
        return {'header': payload, 'records': records, 'cursor': next_cursor,
                'prior_state': old.get('numeric_state', {}),
                'cursor_rebased': cursor is not None and not valid,
                'bytes_read': len(header)+min(budget, max(0, info.st_size-start)),
                'caught_up': start+consumed == info.st_size,
                'partial_or_skipped_line': bool(raw) or discarding,
                'malformed_records': malformed, 'skipped_record_bytes': skipped_bytes,
                'file_size': info.st_size}
