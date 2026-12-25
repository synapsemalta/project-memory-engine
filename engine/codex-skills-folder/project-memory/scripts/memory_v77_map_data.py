# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.7: what lies near one memory by meaning, for the control panel's memory map.

Read-only, like memory_v70_panel_data, whose Reader it uses: the engine's own read connections, never a write, a
task, a lease or a ticket, and no model run. The meaning fingerprints are the ones the project's search already keeps
(pm_vectors); a memory without one is reported as such, never guessed.

nearby() answers two questions about one memory in a single read:
- nearby: the memories closest to it in meaning (8 at most), each with how alike the two are (cosine, 0 to 1);
- clashes: the Review page's look-alike finder aimed at it: decisions and rules that are very close to it (they may say
  the same thing twice) or close with "not" or another number on one side (they may contradict it). Candidates for the
  person to check, never verdicts; nothing is changed.
"""
from __future__ import annotations

from array import array
import importlib.util
import math
from operator import mul
import os
from pathlib import Path
import sys

KINDS = ('decision', 'constraint', 'step', 'task', 'artifact')
NEARBY_MAX = 8             # memories listed as nearby by meaning
NEARBY_FLOOR = 0.25        # below this, two memories share too little meaning to be called near
MAX_CANDIDATES = 4000      # memories compared, the most recently changed first
MAX_CLASHES = 12

_PANEL_DATA = None


def panel_data():
    """memory_v70_panel_data from this folder: its Reader, where() and the look-alike thresholds."""
    global _PANEL_DATA
    if _PANEL_DATA is None:
        spec = importlib.util.spec_from_file_location('pm770_map_panel_data', Path(__file__).with_name('memory_v70_panel_data.py'))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _PANEL_DATA = module
    return _PANEL_DATA


def _unit(blob, dimension):
    """A fingerprint (little-endian 32-bit floats) as a unit-length array, or None when it can't be read."""
    if not isinstance(blob, (bytes, bytearray, memoryview)) or not isinstance(dimension, int) or dimension <= 0:
        return None
    values = array('f')
    try:
        values.frombytes(bytes(blob))
    except (ValueError, TypeError):
        return None
    if len(values) != dimension:
        return None
    if sys.byteorder == 'big':
        values.byteswap()
    norm = math.sqrt(sum(map(mul, values, values)))
    if not norm or not math.isfinite(norm):
        return None
    return array('f', (v / norm for v in values))


def _texts(conn, loads, kind, record_id, version):
    row = conn.execute('SELECT payload_json FROM pm_versions WHERE kind=? AND record_id=? AND version=?',
                       (kind, record_id, version)).fetchone()
    content = ((loads(row['payload_json'], {}) or {}).get('content') or {}) if row else {}
    summary = content.get('summary') or content.get('title') or content.get('description') or content.get('path') or ''
    return str(summary)[:600], str(content.get('body') or content.get('details') or '')[:4000]


def nearby(V, L, project_root, kind, record_id, *, limit=NEARBY_MAX, clock=None):
    """The memories closest in meaning to one memory, and the decisions and rules that may repeat or contradict it."""
    if kind not in KINDS or not isinstance(record_id, str) or not 0 < len(record_id) <= 128:
        raise ValueError('A memory is named by its kind and its ID.')
    limit = max(1, min(NEARBY_MAX, int(limit)))
    data = panel_data()
    state, _ = data.where(os.fspath(project_root))
    if state not in ('here', 'moved_out'):
        return {'state': state, 'found': False, 'fingerprint': False, 'nearby': [], 'clashes': []}
    reader = data.Reader(V, L, project_root, clock=clock)
    with reader.durable() as conn:
        head = conn.execute('SELECT kind,record_id,current_version,status,deleted_at_ms FROM pm_records WHERE kind=? AND record_id=?',
                            (kind, record_id)).fetchone()
        if head is None:
            return {'state': state, 'found': False, 'fingerprint': False, 'nearby': [], 'clashes': []}
        version = head['current_version']
        own = conn.execute('SELECT provider_fingerprint,dimension,vector,model_id FROM pm_vectors WHERE kind=? AND record_id=? '
                           'AND record_version=? ORDER BY created_at_ms DESC', (kind, record_id, version)).fetchall()
        mine = [(row['provider_fingerprint'], _unit(row['vector'], row['dimension'])) for row in own]
        mine = [(provider, vector) for provider, vector in mine if vector is not None]
        if not mine:
            return {'state': state, 'found': True, 'fingerprint': False, 'nearby': [], 'clashes': []}
        # the fingerprint made by the provider most of the project's memories have one from
        counts = {row[0]: row[1] for row in conn.execute(
            'SELECT v.provider_fingerprint,COUNT(*) FROM pm_vectors v JOIN pm_records h ON h.kind=v.kind AND '
            'h.record_id=v.record_id AND h.current_version=v.record_version WHERE h.deleted_at_ms IS NULL '
            'GROUP BY v.provider_fingerprint')}
        provider, target = max(mine, key=lambda pair: counts.get(pair[0], 0))
        model = next(row['model_id'] for row in own if row['provider_fingerprint'] == provider)
        clash_at, duplicate_at = data.alike_limits(L, model)
        floor = L.alike(model, 'near') if hasattr(L, 'alike') else NEARBY_FLOOR
        rows = conn.execute(
            'SELECT v.kind,v.record_id,v.record_version,v.dimension,v.vector,h.status FROM pm_vectors v JOIN pm_records h '
            'ON h.kind=v.kind AND h.record_id=v.record_id AND h.current_version=v.record_version '
            "WHERE v.provider_fingerprint=? AND h.deleted_at_ms IS NULL AND NOT (h.kind='task' AND h.authority='user_intent') "
            "AND h.kind IN ('decision','constraint','step','task','artifact') AND NOT (h.kind=? AND h.record_id=?) "
            'ORDER BY h.updated_at_ms DESC LIMIT ?', (provider, kind, record_id, MAX_CANDIDATES * 2)).fetchall()
        scored, seen = [], set()
        for row in rows:
            key = (row['kind'], row['record_id'])
            if key in seen or len(seen) >= MAX_CANDIDATES:
                continue
            seen.add(key)
            vector = _unit(row['vector'], row['dimension'])
            if vector is None or len(vector) != len(target):
                continue
            scored.append((sum(map(mul, target, vector)), row['kind'], row['record_id'], row['record_version'], row['status']))
        scored.sort(key=lambda x: -x[0])
        near = []
        for score, other_kind, other_id, other_version, status in scored[:limit]:
            if score < floor:
                break
            summary, _ = _texts(conn, data._loads, other_kind, other_id, other_version)
            near.append({'kind': other_kind, 'id': other_id, 'version': other_version, 'status': status,
                         'summary': summary, 'score': round(score, 3)})
        # the look-alike finder aimed at this memory: decisions and rules that apply or wait for the person's OK
        summary, body = _texts(conn, data._loads, kind, record_id, version)
        me = {'kind': kind, 'id': record_id, 'version': version, 'status': head['status'], 'summary': summary, 'body': body}
        clashes = []
        for score, other_kind, other_id, other_version, status in scored:
            if score < clash_at:
                break
            if other_kind not in ('decision', 'constraint') or status not in ('accepted', 'proposed'):
                continue
            other_summary, other_body = _texts(conn, data._loads, other_kind, other_id, other_version)
            other = {'kind': other_kind, 'id': other_id, 'version': other_version, 'status': status,
                     'summary': other_summary, 'body': other_body}
            why = data._clash_reasons(me, other)
            found = 'duplicate' if score >= duplicate_at and not why else 'clash' if why else None
            if found:
                clashes.append({'kind': found, 'score': round(score, 3), 'why': why,
                                'a': {k: me[k] for k in ('kind', 'id', 'version', 'status', 'summary')},
                                'b': {k: other[k] for k in ('kind', 'id', 'version', 'status', 'summary')}})
        clashes.sort(key=lambda p: (p['kind'] != 'clash', -p['score']))
    return {'state': state, 'found': True, 'fingerprint': True, 'nearby': near, 'clashes': clashes[:MAX_CLASHES],
            'compared': len(scored), 'more_clashes': max(0, len(clashes) - MAX_CLASHES)}
