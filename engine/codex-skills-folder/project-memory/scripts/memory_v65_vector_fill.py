# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.7 (F47, F28): a search vector from the project's current model for every saved record.

F47: records carried over when a project was upgraded from an older store (migrate_project)
got keyword entries but never search vectors in this store, so search by meaning could not
find them (one real project: 1,188 of 1,350 records, all 62 decisions
among them). F28: every vector carries its model's fingerprint, so after the search model
changes the old model's vectors no longer match and each record needs one from the new model.

Setup runs `fill` when the person chooses it (Install / update, or Change search model). For
each record with no vector from the current model it embeds exactly the text a save embeds
(Core._embedding_input), calling the model outside any database transaction; then, in one
short write per batch, it publishes each vector with a finished embedding job under one
Setup maintenance receipt, only when the record is unchanged since it was read. Nothing is
deleted: other models' vectors stay, so switching back needs no new work. It is safe beside
open chats: a record saved meanwhile is skipped (its own save queues its own embedding).
Stopping at any point keeps what is done; the next run continues where this one stopped.

Counts, model names and times only are reported: no record text leaves this module except
to the configured local embedding service, exactly as a save sends it.
"""
from __future__ import annotations

import contextlib
import json
import math
import os
import random
import struct
import time
import uuid

SKIPPED_STATUSES = frozenset({'deleted', 'superseded'})
SETUP_OWNER = {'host_session_key': 'setup:search-vectors', 'agent_id': 'setup'}
ACTION = 'fill_search_vectors'
FIRST_BATCH_SECONDS = 300     # a cold model may need minutes to load on a slow computer
BATCH_SECONDS = 120
MAX_BATCH = 32
# 6.7.1 (W33): background steps are short; on a computer without a usable graphics card one note
# can take seconds, so requests are sized to the time left (see _sized).
TIME_MARGIN = 1.6             # a request is sized to take at most 1/1.6 of the time left
TIMED_OUT_SHARE = 0.9         # no answer after at least this share of its time = it timed out
LONG_NOTE_SECONDS = 10        # one note alone not done in this (or half the step) is "too long" here
MAX_DIMENSION = 65536
CALIBRATION_PAIRS = 2000
CALIBRATION_MIN_RECORDS = 30
CALIBRATION_RECORDS = 300
KIND_WORDS = {'decision': 'decisions', 'constraint': 'constraints', 'task': 'requests and tasks',
              'step': 'steps', 'artifact': 'files and artifacts', 'implementation': 'implementation notes',
              'verification': 'checks', 'wording': 'wordings'}


@contextlib.contextmanager
def storage(core):
    """The engine's own Windows storage context (deadlines and fault routing), as every API call
    sets it; Setup calls this module outside a call. Nothing to set up elsewhere."""
    context = getattr(core.L, '_windows_fs_context', None)
    if os.name == 'nt' and context is not None and context.get() is None and hasattr(core.L, '_windows_operation'):
        with core.L._windows_operation(core.directory, core.remaining, core.fault):
            yield
    else:
        yield


def _engine(core):
    """The engine module's own helpers (digest, canonical, metadata, ...), whatever name it was loaded under."""
    return type(core)._provider_identity.__globals__


def ready(core, seconds, model=None):
    """Prepare a Core opened by Setup (activate.core_for) for these direct, bounded steps:
    the same storage contract an API-2 call sets up, current configuration, one deadline.
    With `model`, vectors are for that model while the project's settings still name another:
    Setup fills them first and switches the project only when they are ready (F28)."""
    g = _engine(core)
    core._supported_durable_schema = 8
    core._supported_continuity_schema = 3
    core._writer_protocol = 2
    core.request = {}
    core.known_result = None
    core.interface = g['read_interface'](core.directory / 'config.yaml')
    core.embedding_config = core.L.embed_config(str(core.directory))
    core.configured_embeddings = dict(core.embedding_config)
    if model:
        g['expect'](isinstance(model, str) and 0 < len(model) <= 200 and model.strip() == model,
                    'VALIDATION_ERROR', 'A search model name is required.')
        core.embedding_config = dict(core.embedding_config, model=model)
    core.policy_hash = g['digest']({k: v for k, v in core.interface.items()
                                    if k not in {'logging', 'context', 'jobs', 'runtime_attestation'}})
    core.deadline = time.monotonic() + max(1.0, float(seconds))
    return g


def identity(core, model=None):
    """The provider identity vectors carry for the project's model (or `model`), as saves compute it."""
    ready(core, 5, model)
    return core._provider_identity()


def _fingerprints(g, conn, identity):
    """Current-model fingerprint for every vector dimension stored, so no vector is decoded."""
    dimensions = [row[0] for row in conn.execute('SELECT DISTINCT dimension FROM pm_vectors')]
    return {g['digest'](dict(identity, dimension=d)) for d in dimensions if type(d) is int}


def _stored(conn):
    """(kind, record_id) -> [(record_version, provider_fingerprint, input_sha256, model_id)]."""
    stored = {}
    for row in conn.execute('SELECT kind,record_id,record_version,provider_fingerprint,input_sha256,model_id FROM pm_vectors'):
        stored.setdefault((row[0], row[1]), []).append((row[2], row[3], row[4], row[5]))
    return stored


def _records(core, g, conn):
    """Each current record a save would embed, newest first: kind, id, version, text, its hash."""
    rows = conn.execute('SELECT kind,record_id,current_version,status FROM pm_records WHERE deleted_at_ms IS NULL '
                        'ORDER BY updated_at_ms DESC,kind,record_id').fetchall()
    for row in rows:
        if row[3] in SKIPPED_STATUSES:
            continue
        head, payload = core._head(conn, row[0], row[1])
        if head is None or payload is None or payload.get('status') in SKIPPED_STATUSES:
            continue
        text = core._embedding_input(payload)
        yield {'kind': row[0], 'id': row[1], 'version': head['current_version'], 'text': text,
               'input_sha256': g['digest'](text.encode()), 'request': payload.get('authority') == 'user_intent'}


def _covered(record, vectors, current):
    for version, fingerprint, sha, _ in vectors:
        if fingerprint in current and sha == record['input_sha256'] and (
                version == record['version'] or (record['request'] and version <= record['version'])):
            # A request's later versions keep its summary, and only the summary is embedded.
            return True
    return False


def survey(core, conn, g, identity):
    """(coverage counts, the records still missing a current-model vector)."""
    current = _fingerprints(g, conn, identity)
    stored = _stored(conn)
    missing, by_kind, total = [], {}, 0
    for record in _records(core, g, conn):
        total += 1
        entry = by_kind.setdefault(record['kind'], {'records': 0, 'searchable': 0})
        entry['records'] += 1
        if _covered(record, stored.get((record['kind'], record['id']), ()), current):
            entry['searchable'] += 1
        else:
            missing.append(record)
    others = {}
    for vectors in stored.values():
        for _, fingerprint, _, model in vectors:
            if fingerprint not in current:
                others[model] = others.get(model, 0) + 1
    counts = {'model': identity['model_id'], 'records': total, 'searchable': total - len(missing),
              'missing': len(missing), 'by_kind': dict(sorted(by_kind.items())), 'other_model_vectors': others}
    return counts, missing


def coverage(core, model=None):
    """How many saved records search by meaning can find with the current model (or `model`). Read only."""
    g = ready(core, 30, model)
    identity = core._provider_identity()
    with storage(core), core.connection(maintenance=True) as conn:
        counts, _ = survey(core, conn, g, identity)
    counts['mode'] = core.embedding_config['mode']
    counts['line'] = describe(counts)
    return counts


def describe(counts):
    """One plain sentence for Setup and the health report."""
    if counts.get('mode') == 'off':
        return 'Search by meaning is off for this project; search works by keywords.'
    total, searchable = counts['records'], counts['searchable']
    if not total:
        return 'Nothing is saved yet.'
    if searchable == total:
        return f'All {total} saved notes can be found by meaning with {counts["model"]}.'
    gaps = [f'{entry["records"] - entry["searchable"]} {KIND_WORDS.get(kind, kind)}'
            for kind, entry in counts['by_kind'].items() if entry['records'] > entry['searchable']]
    return (f'{searchable} of {total} saved notes can be found by meaning with {counts["model"]}; '
            f'{total - searchable} are found by keywords only ({", ".join(gaps)}).')


def _vectors(core, texts, identity, timeout):
    """Vectors for `texts` from the configured provider, validated like the job worker's."""
    config = core.embedding_config
    if core.provider:
        values = core.provider(texts, identity, timeout)
    else:
        values = core.L.embed_texts(texts, config['endpoint'], identity['model_id'], timeout=timeout, quiet=True)
    if not isinstance(values, list) or len(values) != len(texts):
        return None
    dimension = None
    out = []
    for vector in values:
        if not isinstance(vector, list) or not 0 < len(vector) <= MAX_DIMENSION:
            return None
        if dimension is None:
            dimension = len(vector)
        if len(vector) != dimension or (identity.get('dimension') is not None and identity['dimension'] != dimension):
            return None
        try:
            floats = [float(v) for v in vector]
            packed = struct.pack('<%df' % dimension, *floats)
        except (TypeError, ValueError, OverflowError, struct.error):
            return None
        if not all(math.isfinite(v) for v in struct.unpack('<%df' % dimension, packed)):
            return None
        out.append(packed)
    return dimension, out


def _receipt(core, g, conn, meta, identity, now):
    owner = g['digest'](SETUP_OWNER)
    receipt = 'RCPT-' + str(uuid.uuid4())
    internal = {'action': ACTION, 'model': identity['model_id']}
    core._insert(conn, 'pm_commits', {
        'receipt_id': receipt, 'owner_key': owner, 'operation_id': str(uuid.uuid4()),
        'operation_type': 'maintenance', 'task_run_id': None, 'store_epoch': meta['pm_store_epoch'],
        'request_sha256': g['digest']({'operation': 'maintenance', 'request': internal}), 'context_id': None,
        'validation_manifest_json': g['canonical']({'project_id': meta['pm_project_id'], 'owner': owner,
                                                    'setup_maintenance': True, 'action': ACTION}),
        'result_json': g['canonical']({'ok': True, 'status': 'search_vectors_filling', 'receipt_id': receipt,
                                       'store_epoch': meta['pm_store_epoch'], 'data': dict(internal, published=0)}),
        'committed_at_ms': now})
    return receipt


def _publish(core, g, conn, receipt, meta, record, identity, dimension, packed, now):
    """One finished embedding job and its vector, exactly as the job worker leaves them."""
    target = {'kind': record['kind'], 'id': record['id'], 'version': record['version'],
              'input_sha256': record['input_sha256'], 'provider': identity}
    payload = {'text': record['text']}
    job_id = str(uuid.uuid4())
    core._insert(conn, 'pm_jobs', {
        'job_id': job_id, 'dedupe_key': g['digest']({'kind': 'embedding', 'target': target, 'payload': payload, 'receipt': receipt}),
        'receipt_id': receipt, 'kind': 'embedding', 'store_epoch': meta['pm_store_epoch'],
        'target_json': g['canonical'](target), 'payload_json': g['canonical'](payload), 'input_sha256': g['digest'](payload),
        'state': 'succeeded', 'attempts': 1, 'max_attempts': int((core.interface.get('jobs') or {}).get('max_attempts', 5)),
        'available_at_ms': now, 'claim_generation': 0, 'created_at_ms': now, 'updated_at_ms': now,
        'result_json': g['canonical']({'record_version': record['version'], 'dimension': dimension,
                                       'filled_by_setup': True, 'attempt_errors': []})})
    return core._publish_vector(conn, {
        'kind': record['kind'], 'record_id': record['id'], 'record_version': record['version'],
        'provider_fingerprint': g['digest'](dict(identity, dimension=dimension)), 'model_id': identity['model_id'],
        'model_revision': identity['model_revision'], 'input_sha256': record['input_sha256'], 'dimension': dimension,
        'encoding': 'f32le', 'vector': packed, 'job_id': job_id, 'created_at_ms': now})


def _unchanged(core, g, conn, record):
    head, payload = core._head(conn, record['kind'], record['id'])
    return bool(head and payload and head['deleted_at_ms'] is None and head['current_version'] == record['version']
                and payload.get('status') not in SKIPPED_STATUSES
                and g['digest'](core._embedding_input(payload).encode()) == record['input_sha256'])


def _sized(batch, left, per_note):
    """6.7.1 (W33): how many notes to send now. A slow computer (the model on its processor)
    can need seconds per note: once the time per note is known (measured, or learned from a
    request that ran out of time), requests are sized to fit the time left. 0: none fits."""
    if per_note is None:
        return batch
    if left < per_note * TIME_MARGIN:
        return 0
    return max(1, min(batch, int(left / (per_note * TIME_MARGIN))))


def fill(core, *, seconds=600, batch=8, progress=None, stop=None, limit=None, model=None,
         per_note=None, exclude=None):
    """Embed every record missing a current-model vector, newest first, within `seconds`.

    progress(dict) is called after each batch; stop() returning True ends the run after the
    batch in hand. Returns counts and a state: complete, stopped, time_up, model_unavailable,
    too_slow, configuration_changed, storage_busy, or off. Raises only for a store that cannot
    be used.

    6.7.1 (W33): `per_note` is the seconds one note took last time (the background keeps it);
    requests are sized to the time left. A request that ran out of time while the model was
    answering is "too_slow", not "model_unavailable": the model is there, just slower than this
    step allows. A single note that alone took longer than a fair share of the step is listed in
    result["too_long"] ((kind, id, version)); `exclude` skips such notes, so one long note can
    never hold up all the others. result["seconds_per_note"] is the new estimate."""
    g = ready(core, seconds, model)
    batch = max(1, min(MAX_BATCH, int(batch)))
    started = time.monotonic()
    deadline = started + max(1.0, float(seconds))
    per_note = float(per_note) if type(per_note) in (int, float) and 0 < per_note < 3600 else None
    result = {'state': 'complete', 'model': core.embedding_config['model'], 'published': 0, 'skipped': 0,
              'already_searchable': 0, 'to_fill': 0, 'receipt_id': None, 'too_long': [],
              'seconds_per_note': per_note}
    if core.embedding_config['mode'] == 'off':
        result['state'] = 'off'
        return result
    identity = core._provider_identity()
    with storage(core), core.connection(maintenance=True) as conn:
        meta = g['metadata'](conn)
        g['expect'](meta.get('schema_version') == '8' and meta.get('pm_project_id') and meta.get('pm_store_epoch'),
                    'RECOVERY_REQUIRED', 'Finish this project\'s upgrade before adding search vectors.')
        g['expect'](meta.get('pm_store_path') == core.db, 'SCOPE_MISMATCH',
                    'This store was copied or moved; Project Memory Setup must attach it before it changes it.')
        counts, missing = survey(core, conn, g, identity)
    if exclude:
        missing = [record for record in missing if (record['kind'], record['id'], record['version']) not in exclude]
    if limit is not None:
        missing = missing[:max(0, int(limit))]
    result.update(already_searchable=counts['searchable'], to_fill=len(missing), records=counts['records'],
                  missing=counts['missing'])

    def report(state=None):
        if progress is not None:
            progress({'event': 'progress', 'state': state or 'filling', 'model': identity['model_id'],
                      'done': result['published'] + result['skipped'], 'published': result['published'],
                      'skipped': result['skipped'], 'total': len(missing),
                      'elapsed_seconds': round(time.monotonic() - started, 1)})

    report('starting')
    first = True
    start = 0
    while start < len(missing):
        if stop is not None and stop():
            result['state'] = 'stopped'
            break
        now_mono = time.monotonic()
        if now_mono >= deadline:
            result['state'] = 'time_up'
            break
        size = _sized(batch, deadline - now_mono, per_note)
        if not size and not first:
            result['state'] = 'time_up'      # not even one note fits the time left: next step
            break
        size = max(1, size)                  # a run always tries one note: the estimate may be stale
        chunk = missing[start:start + size]
        timeout = max(1.0, min(deadline - now_mono, FIRST_BATCH_SECONDS if first else BATCH_SECONDS))
        core.fault('provider_boundary')
        asked = time.monotonic()
        answer = _vectors(core, [record['text'] for record in chunk], identity, timeout)
        took = time.monotonic() - asked
        first = False
        if answer is None:
            if took < timeout * TIMED_OUT_SHARE:
                result['state'] = 'model_unavailable'
                break
            # 6.7.1 (W33): it ran out of time while the model was working on it.
            if len(chunk) == 1 and timeout >= min(LONG_NOTE_SECONDS, float(seconds) / 2):
                # One note alone took longer than a fair share of the step: set it aside (Finish
                # now prepares it) and keep the estimate the other notes gave.
                record = chunk[0]
                result['too_long'].append((record['kind'], record['id'], record['version']))
                start += 1
                continue
            per_note = max(per_note or 0.0, took / len(chunk))
            result['seconds_per_note'] = round(per_note, 3)
            result['state'] = 'too_slow'
            break
        sample = took / len(chunk)
        per_note = sample if per_note is None else (per_note + sample) / 2
        result['seconds_per_note'] = round(per_note, 3)
        start += len(chunk)
        dimension, packed = answer
        # Settings are read again after the model call, as the job worker does: a model
        # changed meanwhile makes these vectors the wrong model's, so nothing is published.
        if core.L.embed_config(str(core.directory)) != core.configured_embeddings or core._provider_identity() != identity:
            result['state'] = 'configuration_changed'
            break
        core.deadline = time.monotonic() + 30
        try:
            written = _write_batch(core, g, meta, identity, chunk, dimension, packed, result)
        except g['PMError'] as error:
            if getattr(error, 'code', None) != 'STORAGE_BUSY':
                raise
            # The store stayed busy (a long save elsewhere): this batch is left for next time.
            result['state'] = 'storage_busy'
            break
        if written:
            report()
    result['elapsed_seconds'] = round(time.monotonic() - started, 1)
    report(result['state'])
    return result


def _write_batch(core, g, meta, identity, chunk, dimension, packed, result):
    """One short write: each unchanged note's vector and finished job, then the receipt's counts.
    `result` changes only once the write committed (a failed commit leaves it as it was)."""
    receipt, published, skipped = result['receipt_id'], result['published'], result['skipped']
    with storage(core), core.connection(write=True, maintenance=True) as conn:
        current = g['metadata'](conn)
        g['expect'](current.get('pm_project_id') == meta['pm_project_id'] and
                    current.get('pm_store_epoch') == meta['pm_store_epoch'],
                    'EPOCH_CHANGED', 'The project store changed identity while search vectors were being added.')
        conn.pm_authorized = True
        now = core._clock_check(conn)
        if receipt is None:
            receipt = _receipt(core, g, conn, meta, identity, now)
        for record, vector in zip(chunk, packed):
            target = {'kind': record['kind'], 'id': record['id'], 'version': record['version'],
                      'input_sha256': record['input_sha256']}
            if not _unchanged(core, g, conn, record) or core._existing_vector(conn, target, identity):
                # Saved again meanwhile (its own save embeds it), or its vector appeared.
                skipped += 1
                continue
            _publish(core, g, conn, receipt, meta, record, identity, dimension, vector, now)
            published += 1
        conn.execute('UPDATE pm_commits SET result_json=? WHERE receipt_id=?', (g['canonical']({
            'ok': True, 'status': 'search_vectors_filled', 'receipt_id': receipt,
            'store_epoch': meta['pm_store_epoch'],
            'data': {'action': ACTION, 'model': identity['model_id'], 'published': published,
                     'skipped': skipped}}), receipt))
    result.update(receipt_id=receipt, published=published, skipped=skipped)
    return True


def _unit(values):
    norm = math.sqrt(sum(x * x for x in values))
    return [x / norm for x in values] if norm else None


def _model_keys(conn, model_id, fingerprints):
    """(kind, record_id) -> rowid of its newest vector from that model (no vector decoded)."""
    out = {}
    for row in conn.execute('SELECT kind,record_id,provider_fingerprint,rowid FROM pm_vectors WHERE model_id=? '
                            'ORDER BY record_version DESC', (model_id,)):
        if row[2] in fingerprints and (row[0], row[1]) not in out:
            out[(row[0], row[1])] = row[3]
    return out


def _decoded(conn, rowids):
    out = {}
    for rowid in rowids:
        row = conn.execute('SELECT dimension,vector FROM pm_vectors WHERE rowid=?', (rowid,)).fetchone()
        out[rowid] = _unit(struct.unpack('<%df' % row[0], row[1])) if row else None
    return out


def calibrate_cutoff(core, previous_identity, previous_cutoff, *, model=None, pairs=CALIBRATION_PAIRS,
                     records=CALIBRATION_RECORDS, seed=0):
    """The new model's cut-off that is as selective as `previous_cutoff` was for the previous model.

    The cut-off keeps weakly related notes out of results, so the same random pairs of saved
    records are compared under both models and the new cut-off lets through the same share of
    pairs as the old one did. Needs both models' vectors for at least CALIBRATION_MIN_RECORDS
    records (true right after a fill, since nothing is deleted); otherwise None. With `model`,
    for that model before the project's settings name it."""
    g = ready(core, 60, model)
    identity = core._provider_identity()
    generator = random.Random(seed)
    with core.connection(maintenance=True) as conn:
        new = _model_keys(conn, identity['model_id'], _fingerprints(g, conn, identity))
        old = _model_keys(conn, previous_identity['model_id'], _fingerprints(g, conn, previous_identity))
        shared = sorted(set(new) & set(old))
        if len(shared) < CALIBRATION_MIN_RECORDS:
            return None
        chosen = generator.sample(shared, min(len(shared), records))
        new_vectors = _decoded(conn, [new[key] for key in chosen])
        old_vectors = _decoded(conn, [old[key] for key in chosen])
    usable = [key for key in chosen if new_vectors[new[key]] and old_vectors[old[key]]]
    if len(usable) < CALIBRATION_MIN_RECORDS:
        return None
    sample = []
    for _ in range(pairs):
        a, b = generator.sample(usable, 2)
        sample.append((sum(x * y for x, y in zip(old_vectors[old[a]], old_vectors[old[b]])),
                       sum(x * y for x, y in zip(new_vectors[new[a]], new_vectors[new[b]]))))
    above = sum(1 for before, _ in sample if before >= previous_cutoff) / len(sample)
    after = sorted((value for _, value in sample), reverse=True)
    index = min(len(after) - 1, max(0, int(round(above * len(after))) - 1))
    cutoff = after[index] if above > 0 else max(after) + 1e-6
    return {'cutoff': round(min(0.95, max(0.05, cutoff)), 3), 'previous_cutoff': previous_cutoff,
            'share_of_pairs_passing': round(above, 4), 'records_with_both': len(shared),
            'records_compared': len(usable), 'pairs': len(sample)}
