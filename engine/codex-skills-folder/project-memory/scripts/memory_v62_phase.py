# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Lexical current SQL inputs. This module stores no permission or result.

The owning transaction excludes writes while inputs exist, including writes
through a raw cursor. Separate transactions and external cuts start over.
"""
from __future__ import annotations
import sqlite3
import re
import threading
import functools
import copy
import sys
import weakref
from collections import OrderedDict
from itertools import chain, islice
from types import BuiltinFunctionType


# These are accounting implementation limits, not input/retention/depth limits.
# Exceeding either fast-path bound uses the unchanged full walker below.
_SIZE_BATCH = 256
_SIZE_OBJECT_LIMIT = 4096
_SIZE_CONTAINER_TYPES = (dict, list, tuple)
_SIZE_NATIVE_TYPES = (*_SIZE_CONTAINER_TYPES, str, bytes, int, float, bool, type(None))
_SIZE_CONTAINER_IDS = frozenset(map(id, _SIZE_CONTAINER_TYPES))
_SIZE_NATIVE_IDS = frozenset(map(id, _SIZE_NATIVE_TYPES))
# Instrumented/custom sizeof must keep the original call and exception order.
_SIZEOF_NATIVE = (sys.getsizeof if type(sys.getsizeof) is BuiltinFunctionType
                  and sys.getsizeof.__self__ is sys
                  and sys.getsizeof.__name__ == 'getsizeof' else None)


def _native_owned_size(value):
    """Exact native graph charge; None requests the original ordered walker.

    Charge each identity once, not each equal value. No decoder, equality/hash
    hook, string encoding or source/permission predicate runs here. Collect
    bounded native frontiers with built-in iterators instead of scheduling every atom
    through the Python stack loop. Only native containers enter that stack.
    Unknown objects cause fallback BEFORE any sizeof call, so their hooks and
    errors still occur only in the original traversal order. No graph or size
    result is retained after this call.
    """
    if _SIZEOF_NATIVE is None or sys.getsizeof is not _SIZEOF_NATIVE:
        return None
    objects = {id(value): value}
    queued = {id(value)}
    pending = [value]
    while pending:
        parent = pending.pop()
        children = (chain(parent.keys(), parent.values()) if type(parent) is dict
                    else iter(parent))
        while True:
            batch = tuple(islice(children, _SIZE_BATCH))
            if not batch:
                break
            # Test TYPE IDENTITIES, never hash/compare an unknown metaclass.
            kinds = set(map(id, map(type, batch)))
            if not kinds.issubset(_SIZE_NATIVE_IDS):
                return None
            # Conservative prefix bound; duplicates can cause early fallback,
            # never a truncated or underestimated retained charge.
            if len(objects) + len(batch) > _SIZE_OBJECT_LIMIT:
                return None
            objects.update(zip(map(id, batch), batch))
            if not kinds.isdisjoint(_SIZE_CONTAINER_IDS):
                for kind, child in zip(map(type, batch), batch):
                    if kind is dict or kind is list or kind is tuple:
                        identity = id(child)
                        if identity not in queued:
                            queued.add(identity)
                            pending.append(child)
    # Native sizeof has no user callbacks. Discovery order cannot affect the
    # sum; aliases/cycles are represented by one strong local identity entry.
    return sum(map(_SIZEOF_NATIVE, objects.values()))


def _owned_size(value):
    # Only decoded dict/list graph roots use the batched path. Tuple keys and
    # scalar facets retain their original accounting, including code identities.
    if type(value) is dict or type(value) is list:
        size = _native_owned_size(value)
        if size is not None:
            return size
    # Exact original walker, also used for unusual or large/deep native graphs.
    # Pure JSON/container values only. Count retained objects without invoking
    # user hooks; shared nodes in one value are charged once. No query limit or
    # refusal changes when an interpretation is too large to keep in the arena.
    seen=set();pending=[value];size=0
    while pending:
        item=pending.pop();identity=id(item)
        if identity in seen:continue
        seen.add(identity);size+=sys.getsizeof(item)
        if type(item) is dict:
            pending.extend(item.keys());pending.extend(item.values())
        elif type(item) in (list,tuple):pending.extend(item)
    return size


def _operand_scalar(value):
    # Only fixed, immutable field/reference operands enter the shared arena.
    # Validation outcomes are never facets. Native documents have one private
    # phase owner and are copied only when they leave that owner.
    scalar = (str, bytes, int, float, bool, type(None))
    return type(value) in scalar or (type(value) is tuple and len(value) <= 64
                                    and all(type(v) in scalar for v in value))


class _NativeDocument:
    """One privately retained parser graph and weak references to its cells."""
    def __init__(self, key, document, graph_size):
        self.key, self.document, self.graph_size = key, document, graph_size
        self.cells = weakref.WeakSet()


class _DocumentCell:
    """One phase-owned native graph, with lazy non-authorizing scalar facets.

    A cell never owns its Inputs/Core. Its decoder is invoked only at the first
    original value access, not when a facet with an independent producer is used.
    Returned containers are private borrows; export() always creates an owned
    result. No cell survives as usable input after its owning phase expires.
    """
    __slots__ = ('owner', 'key', 'number', 'raw', 'decoder', 'document',
                 'decoded', 'base_size', 'graph_size', 'share_document', 'native', '__weakref__')

    def __init__(self, owner, key, number, raw, decoder, base_size, share_document=False):
        self.owner = weakref.ref(owner)
        self.key, self.number = key, number
        self.raw, self.decoder = raw, decoder
        self.document, self.decoded = None, False
        self.base_size, self.graph_size = base_size, 0
        self.share_document = share_document
        self.native = None

    def _owner(self):
        owner = self.owner()
        if owner is None or not owner.active or not owner.raw.in_transaction:
            raise RuntimeError('Current proof document has expired')
        return owner

    def value(self):
        owner = self._owner()
        if not self.decoded:
            if self.share_document:
                self.native = owner._native_document(self.raw, self.decoder)
                self.native.cells.add(self)
                value, graph_size = self.native.document, self.native.graph_size
            else:
                value = self.decoder(self.raw)
                # Preserve decoder/fault invalidation before accounting.
                self._owner()
                graph_size = _owned_size(value)
            self._owner()
            self.document, self.decoded = value, True
            self.graph_size = graph_size
            owner._resize_cell(self)
        elif self.native is not None and owner._native_retained(self.native):
            owner.values.move_to_end(self.native.key)
        return self.document

    def facet(self, program, produce):
        owner = self._owner()
        # The raw bytes and decoder are bound ONCE by the cell. A monotonically
        # assigned phase-local number cannot alias an evicted/recreated cell.
        key = (('cell-facet', self.number), program)
        if key in owner.values:
            owner.values.move_to_end(key)
            return owner.values[key][0]
        result = produce()
        self._owner()
        if _operand_scalar(result) and owner._cell_retained(self):
            cost = sys.getsizeof(result) if type(result) is not tuple else _owned_size(result)
            owner._retain(key, result, _owned_size(key) + cost)
        return result

    def evaluate(self, produce):
        """Run a reached pure validation without retaining its unused result.

        Keep the same pre/post-producer lifetime cuts as a facet miss. This is
        not a cached success: the producer runs at every reached evaluation.
        No new clock, decoder, authority predicate or persistent value is added.
        """
        self._owner()
        result = produce()
        self._owner()
        return result

    def export(self, path=()):
        value = self.value()
        for part in path:
            value = value[part]
        return _owned_copy(value)


_COPY_ATOMS = (str, bytes, int, float, bool, type(None))


def _owned_copy(value):
    """Own native JSON containers without per-atom generic copy dispatch.

    Iterative traversal adds no recursion ceiling to callers that previously
    returned a freshly decoded document. Exact leaves keep their Python value,
    type and identity, including non-finite numbers. Aliases and cycles within
    native dict/list graphs are preserved. Encountering any non-native object
    abandons this hook-free traversal and uses the original deepcopy for the
    whole value, not a partially built memo. No result is retained or reused.
    """
    kind = type(value)
    if kind in _COPY_ATOMS:
        return value
    if kind not in (dict, list):
        return copy.deepcopy(value)
    result = {} if kind is dict else []
    memo = {id(value): result}
    pending = [(result, iter(value.items()) if kind is dict else iter(value), kind)]
    while pending:
        target, iterator, parent_kind = pending[-1]
        try:
            entry = next(iterator)
        except StopIteration:
            pending.pop()
            continue
        if parent_kind is dict:
            key, item = entry
            if type(key) not in _COPY_ATOMS:
                return copy.deepcopy(value)
        else:
            item = entry
        child_kind = type(item)
        frame = None
        if child_kind in _COPY_ATOMS:
            owned = item
        elif child_kind in (dict, list):
            identity = id(item)
            if identity in memo:
                owned = memo[identity]
            else:
                owned = {} if child_kind is dict else []
                memo[identity] = owned
                frame = (owned, iter(item.items()) if child_kind is dict else iter(item), child_kind)
        else:
            return copy.deepcopy(value)
        if parent_kind is dict:
            target[key] = owned
        else:
            target.append(owned)
        if frame is not None:
            pending.append(frame)
    return result


class OperandVisit:
    """A lexical private borrow of a whole exact-cell graph, never a grant."""
    def __init__(self, inputs, mode, raw, decoder, share_document=False):
        self.owner = weakref.ref(inputs)
        self.mode, self.raw, self.decoder = mode, raw, decoder
        self.share_document = share_document
        self.cell = None
        self.closed = False

    def _owner(self):
        inputs = self.owner()
        if self.closed or inputs is None or not inputs.active or not inputs.raw.in_transaction:
            raise RuntimeError('Current proof operand visit has expired')
        return inputs

    def _cell(self):
        owner = self._owner()
        if self.cell is None:
            self.cell = owner._cell(self.mode, self.raw, self.decoder, share_document=self.share_document)
        return self.cell

    def __enter__(self):
        self._owner()
        return self

    def __exit__(self, *unused):
        self.cell = None
        self.closed = True

    def value(self):
        return self._cell().value()

    def facet(self, program, produce):
        return self._cell().facet(program, produce)

    def evaluate(self, produce):
        return self._cell().evaluate(produce)

    def item(self, path):
        # Native projection is cheaper than building/hash-accounting an arena
        # entry for every field. Missing keys and container errors occur here,
        # at the original reached expression, with no eager field extraction.
        value = self.value()
        for field in path:
            value = value[field]
        return value

    def get(self, field, default=None):
        return self.value().get(field, default)

    def __getitem__(self, field):
        return self.item((field,))

    def keys(self, path=()):
        return tuple(self.item(path))

    def export(self):
        return self._cell().export()


# Only these literal, side-effect-free product read shapes participate. All
# other SQL reaches the original connection, including functions, PRAGMAs,
# writes, experimental caller SQL and unsupported parameter types. The catalog
# is deliberately not a SQL parser or an authorization allowlist.
_PROOF_SELECTS = frozenset({
    'SELECT * FROM pm_records ORDER BY kind,record_id',
    'SELECT * FROM pm_records WHERE required_candidate=1 ORDER BY kind,record_id',
    'SELECT * FROM pm_changes WHERE receipt_id=? ORDER BY ordinal',
    'SELECT * FROM pm_changes WHERE receipt_id=? ORDER BY ordinal LIMIT ?',
    'SELECT * FROM pm_commits WHERE operation_id=?',
    'SELECT * FROM pm_commits WHERE operation_id=? LIMIT ?',
    'SELECT * FROM pm_commits WHERE owner_key=? AND operation_id=?',
    'SELECT * FROM pm_commits WHERE owner_key=? AND operation_id=? LIMIT ?',
    'SELECT * FROM pm_commits WHERE receipt_id=?',
    'SELECT * FROM pm_commits WHERE receipt_id=? LIMIT ?',
    'SELECT * FROM pm_contexts WHERE context_id=?',
    'SELECT * FROM pm_contexts WHERE context_id=? LIMIT ?',
    'SELECT * FROM pm_continuity_receipts WHERE owner_key=? AND operation_id=?',
    'SELECT * FROM pm_continuity_receipts WHERE owner_key=? AND operation_id=? LIMIT ?',
    'SELECT * FROM pm_delivery_inbox WHERE task_run_id=? AND store_epoch=? ORDER BY applied_at_ms DESC LIMIT 2048',
    'SELECT * FROM pm_input_events WHERE event_id=?',
    'SELECT * FROM pm_input_events WHERE event_id=? LIMIT ?',
    'SELECT * FROM pm_jobs WHERE job_id IN (',
    'SELECT * FROM pm_jobs WHERE job_id IN ( LIMIT ?',
    'SELECT * FROM pm_jobs WHERE job_id=?',
    'SELECT * FROM pm_jobs WHERE job_id=? LIMIT ?',
    'SELECT * FROM pm_jobs WHERE receipt_id=? ORDER BY job_id',
    'SELECT * FROM pm_jobs WHERE receipt_id=? ORDER BY job_id LIMIT ?',
    'SELECT * FROM pm_jobs WHERE receipt_id=? ORDER BY kind,job_id',
    'SELECT * FROM pm_jobs WHERE receipt_id=? ORDER BY kind,job_id LIMIT ?',
    'SELECT * FROM pm_records WHERE kind=? AND record_id=?',
    'SELECT * FROM pm_records WHERE kind=? AND record_id=? LIMIT ?',
    'SELECT * FROM pm_request_actions WHERE active_request_id=? AND action_id=?',
    'SELECT * FROM pm_request_actions WHERE active_request_id=? AND action_id=? LIMIT ?',
    'SELECT * FROM pm_request_actions WHERE active_request_id=? ORDER BY action_id LIMIT 65',
    'SELECT * FROM pm_request_bindings WHERE task_run_id=? AND active_request_id=?',
    'SELECT * FROM pm_request_bindings WHERE task_run_id=? AND active_request_id=? LIMIT ?',
    'SELECT * FROM pm_request_bindings WHERE task_run_id=? AND binding_state IN (?,?)',
    'SELECT * FROM pm_request_bindings WHERE task_run_id=? AND binding_state IN (?,?) LIMIT ?',
    'SELECT * FROM pm_request_bindings WHERE task_run_id=? ORDER BY active_request_id LIMIT 65',
    'SELECT * FROM pm_task_runs WHERE task_run_id=?',
    'SELECT * FROM pm_task_runs WHERE task_run_id=? LIMIT ?',
    'SELECT * FROM pm_versions WHERE kind=? AND record_id=? AND version=?',
    'SELECT * FROM pm_versions WHERE kind=? AND record_id=? AND version=? LIMIT ?',
    'SELECT * FROM pm_versions WHERE operation_id=? ORDER BY kind,record_id,version',
    'SELECT * FROM pm_versions WHERE operation_id=? ORDER BY kind,record_id,version LIMIT ?',
    'SELECT * FROM pm_worktrees WHERE worktree_id=?',
    'SELECT * FROM pm_worktrees WHERE worktree_id=? AND active=1',
    'SELECT * FROM pm_worktrees WHERE worktree_id=? AND active=1 LIMIT ?',
    'SELECT * FROM pm_worktrees WHERE worktree_id=? LIMIT ?',
    'SELECT action_id FROM pm_request_actions WHERE active_request_id=? ORDER BY action_id LIMIT 65',
    'SELECT job_id FROM pm_jobs WHERE receipt_id=?',
    'SELECT job_id FROM pm_jobs WHERE receipt_id=? LIMIT ?',
    'SELECT job_id FROM pm_jobs WHERE receipt_id=? ORDER BY job_id',
    'SELECT job_id FROM pm_jobs WHERE receipt_id=? ORDER BY job_id LIMIT ?',
    'SELECT job_id,kind,state FROM pm_jobs WHERE receipt_id=? ORDER BY job_id',
    'SELECT job_id,kind,state FROM pm_jobs WHERE receipt_id=? ORDER BY job_id LIMIT ?',
    'SELECT kind,record_id FROM pm_records WHERE record_id=? ORDER BY kind',
    'SELECT kind,record_id FROM pm_records WHERE record_id=? ORDER BY kind LIMIT ?',
    "SELECT operation_id FROM pm_versions WHERE kind='task' AND record_id=? AND version=?",
    "SELECT operation_id FROM pm_versions WHERE kind='task' AND record_id=? AND version=? LIMIT ?",
    'SELECT receipt_id FROM pm_commits WHERE owner_key=? AND operation_id=?',
    'SELECT receipt_id FROM pm_commits WHERE owner_key=? AND operation_id=? LIMIT ?',
    'SELECT receipt_id,owner_key,operation_id,operation_type,task_run_id,store_epoch FROM pm_commits WHERE operation_id=? AND store_epoch=? ORDER BY receipt_id',
    'SELECT receipt_id,owner_key,operation_id,operation_type,task_run_id,store_epoch FROM pm_commits WHERE operation_id=? AND store_epoch=? ORDER BY receipt_id LIMIT ?',
    'SELECT receipt_id,owner_key,task_run_id FROM pm_commits WHERE operation_id=? AND store_epoch=? LIMIT 17',
    'SELECT state,envelope_sha256 FROM pm_input_events WHERE event_id=?',
    'SELECT state,envelope_sha256 FROM pm_input_events WHERE event_id=? LIMIT ?',
    'SELECT task_run_id,task_id,worktree_id FROM pm_task_runs WHERE task_run_id=?',
    'SELECT task_run_id,task_id,worktree_id FROM pm_task_runs WHERE task_run_id=? LIMIT ?',
    'SELECT worktree_id FROM pm_task_runs WHERE task_run_id=?',
    'SELECT worktree_id FROM pm_task_runs WHERE task_run_id=? LIMIT ?',
})
_QUERY_LIMIT = 128
_QUERY_BYTES = 2 * 1024 * 1024


@functools.lru_cache(maxsize=128)
def _query_shape(sql):
    if type(sql) is not str or sql not in _PROOF_SELECTS:
        return None
    projection, _, tail = sql[7:].partition(' FROM ')
    table = tail.split(' ', 1)[0]
    fields = None if projection == '*' else tuple(projection.split(','))
    return table, tail, fields


class _ProofRows:
    """One demand-read SQL stream. It contains rows, never a proof verdict.

    Prefixes are shared, not prematurely exhausted. In particular, one() never
    fetches a second row to discover uniqueness. all() exhausts rows only where
    the original consumer used fetchall/list. A later malformed row therefore still fails at
    the later fetch, rather than at the first observation of its relation.
    """
    def __init__(self, bank, cursor, shape, key):
        self.bank = weakref.ref(bank)
        self.cursor = cursor
        self.shape, self.key = shape, key
        self.description = cursor.description
        self.names = tuple(x[0] for x in self.description) if self.description else ()
        self.rows = []
        self.complete = False
        self.closed = False
        self.retained = False
        self.charge = 0

    def live(self):
        bank = self.bank()
        if bank is None:
            raise RuntimeError('Current proof row stream has expired')
        bank.live()
        if self.closed:
            raise RuntimeError('Current proof row stream has expired')
        return bank

    def close(self):
        if self.closed:
            return
        self.closed = True
        cursor, self.cursor = self.cursor, None
        self.rows.clear()
        if cursor is not None:
            try:
                cursor.close()
            except sqlite3.Error:
                # Cleanup must not replace the original refused operation.
                pass

    def _append(self, row):
        bank = self.live()
        self.rows.append(row)
        # SQLite's configured native Row contains immutable scalar cells. No
        # JSON traversal/copy, decoder callback or validation runs here. The
        # per-row overcharge includes duplicate scalar references and pointers.
        charge = sys.getsizeof(row) + 16 + sum(sys.getsizeof(v) for v in row)
        bank.grow(self, charge)

    def at(self, index):
        self.live()
        if index < len(self.rows):
            return self.rows[index]
        if self.complete:
            return None
        try:
            row = self.cursor.fetchone()
        except BaseException:
            # Do not memoize either an exception or a successful prefix of a
            # failed query. Existing consumers still receive this exception.
            bank = self.bank()
            if bank is not None:
                bank.forget(self)
            raise
        if row is None:
            self.complete = True
            self.cursor.close()
            self.cursor = None
            return None
        self._append(row)
        return row

    def all(self):
        self.live()
        if not self.complete:
            try:
                remainder = self.cursor.fetchall()
            except BaseException:
                bank = self.bank()
                if bank is not None:
                    bank.forget(self)
                raise
            for row in remainder:
                self._append(row)
            self.complete = True
            self.cursor.close()
            self.cursor = None
        return self.rows

    def owned(self, row, fields):
        if row is None:
            return None
        # Public/helper returns never expose a retained dictionary. A subset
        # projection is allowed only from a completely observed, unlimited
        # singleton/empty wider relation with the same WHERE and typed args.
        return dict(row) if fields is None else {name: row[name] for name in fields}


class _QueryBank:
    """A bounded, transaction-local relational acquisition owner.

    No root, transaction, callback, filesystem observation or authority decision
    can use a row bank from an earlier read segment. Normal-table classification
    is only an optimization guard; a mismatch/error falls back to original SQL
    and never authorizes an operation or claims a successful inventory.
    """
    def __init__(self, inputs):
        self.owner = weakref.ref(inputs)
        self.thread = threading.get_ident()
        self.entries = OrderedDict()
        self.by_relation = {}
        self.streams = weakref.WeakSet()
        self.bytes = 0
        self.sequence = 0
        self.tables = None

    def live(self):
        owner = self.owner()
        if owner is None or not owner.active or not owner.raw.in_transaction:
            raise RuntimeError('Current proof acquisition has expired')
        return owner

    def expire(self):
        for stream in tuple(self.streams):
            stream.close()
        self.entries.clear()
        self.by_relation.clear()
        self.streams.clear()
        self.bytes = 0
        self.tables = None

    def forget(self, stream):
        if stream.retained:
            self.entries.pop(stream.key, None)
            keys = self.by_relation.get(stream.key[0], [])
            if stream.key in keys:
                keys.remove(stream.key)
            if not keys:
                self.by_relation.pop(stream.key[0], None)
            self.bytes -= stream.charge
            stream.retained = False
        # An all() call may still own its original fetchall materialization.
        # That scratch result is not a new cache entry. Phase expiry closes it.

    def grow(self, stream, charge):
        if not stream.retained:
            return
        while self.entries and self.bytes + charge > _QUERY_BYTES:
            victim = next(iter(self.entries.values()))
            self.forget(victim)
        if stream.retained:
            stream.charge += charge
            self.bytes += charge

    def _normal_tables(self, owner):
        if self.tables is None:
            self.tables = set()
            cursor = None
            try:
                # Only on a proposed replay, AFTER an earlier original execute
                # has succeeded. Streams never reused need no schema probe.
                # This optional bounded schema observation may only disable reuse.
                # Views, virtual/generated and custom-collation tables cannot
                # smuggle dynamic expressions into a repeated field SELECT.
                cursor = owner.raw.execute("SELECT substr(name,1,257) AS name,type,substr(sql,1,4097) AS sql FROM sqlite_master WHERE type='table' LIMIT 129")
                rows = cursor.fetchall()
                if len(rows) <= 128:
                    for row in rows:
                        text = row['sql']
                        if (row['type'] != 'table' or type(text) is not str or len(text) > 4096
                                or type(row['name']) is not str or len(row['name']) > 256):
                            continue
                        if (not re.match(r'^CREATE\s+TABLE\b', text, re.I)
                                or re.search(r'\b(VIRTUAL|GENERATED|COLLATE|CURRENT_TIME|CURRENT_DATE|CURRENT_TIMESTAMP)\b|\bAS\s*\(', text, re.I)):
                            continue
                        self.tables.add(row['name'])
            except sqlite3.Error:
                self.tables.clear()
            finally:
                if cursor is not None:
                    try:
                        cursor.close()
                    except sqlite3.Error:
                        pass
        return self.tables

    def acquire(self, sql, args, *, retain=True):
        owner = self.live()
        shape = _query_shape(sql) if type(sql) is str else None
        # Preserve sqlite3 binding/thread/factory behaviour on all unsupported
        # paths. Neither subclass hooks nor a Python key hash runs first.
        typed = None
        if (shape is not None and type(args) in (tuple, list)
                and owner.raw.row_factory is sqlite3.Row and owner.raw.text_factory is str
                and threading.get_ident() == self.thread):
            typed = owner._sql_operands(args)
        if (not retain and typed is not None and _SIZEOF_NATIVE is not None
                and sys.getsizeof is _SIZEOF_NATIVE):
            # Inputs already owns this exact point/bounded/batch result. Avoid
            # a second retained relation below that owner, but use the original
            # stream/fetch/row-projection implementation and expiry checks.
            # Unknown query/factory/binding/thread paths and instrumented sizeof
            # keep the complete original acquisition below, including hook/error
            # ordering. This branch adds neither an eager fetch nor a schema read.
            cursor = owner.raw.execute(sql, args)
            stream = _ProofRows(self, cursor, shape, None)
            self.streams.add(stream)
            return stream, shape[2]
        if typed is not None:
            relation = (shape[0], shape[1], typed)
            for key in reversed(self.by_relation.get(relation, ())):
                stream = self.entries[key]
                same_projection = shape[2] == stream.shape[2]
                # Projection can change SQLite's chosen covering index and its
                # unspecified tie order. Share a *different* projection only
                # after the original unlimited SELECT has actually reached EOF
                # with at most one row. Never infer uniqueness from an index,
                # a successful validator, a prefix, or a LIMIT-truncated set.
                single_relation = (stream.complete and len(stream.rows) <= 1
                                   and ' LIMIT ' not in shape[1])
                subset = (shape[2] is not None and single_relation
                          and all(x in stream.names for x in shape[2]))
                if same_projection or subset:
                    if shape[0] in self._normal_tables(owner):
                        self.entries.move_to_end(key)
                        return stream, shape[2]
                    break
        # The exact original statement executes at the original execute cut.
        # Unknown columns/functions, invalid bindings and SQL errors still occur
        # here; no speculative wider query, prefetch, LIMIT rewrite or sorting.
        cursor = owner.raw.execute(sql, args)
        self.sequence += 1
        key = ((shape[0], shape[1], typed), self.sequence) if typed is not None else None
        stream = _ProofRows(self, cursor, shape, key)
        self.streams.add(stream)
        if typed is not None and (self.tables is None or shape[0] in self.tables):
            # Code/argument sizes are charged once. Table rows are charged only
            # when reached by an original fetch, not by a graph-size walk.
            charge = (sys.getsizeof(key) + sys.getsizeof(key[0]) + sys.getsizeof(self.sequence)
                      + sys.getsizeof(shape[0]) + sys.getsizeof(shape[1]) + sys.getsizeof(typed)
                      + sum(sys.getsizeof(pair) + sum(sys.getsizeof(v) for v in pair) for pair in typed)
                      + sys.getsizeof(stream) + sys.getsizeof(stream.__dict__) + sys.getsizeof(stream.rows)
                      + sys.getsizeof(stream.names) + sum(sys.getsizeof(v) for v in stream.names)
                      + sys.getsizeof(stream.description)
                      + sum(sys.getsizeof(column) + sum(sys.getsizeof(v) for v in column)
                            for column in stream.description)
                      + sys.getsizeof(cursor))
            if charge <= _QUERY_BYTES:
                while self.entries and (len(self.entries) >= _QUERY_LIMIT or self.bytes + charge > _QUERY_BYTES):
                    self.forget(next(iter(self.entries.values())))
                stream.retained, stream.charge = True, charge
                self.entries[key] = stream
                self.by_relation.setdefault(key[0], []).append(key)
                self.bytes += charge
        return stream, shape[2] if shape is not None else None

    def borrowed_all(self, sql, args):
        stream, fields = self.acquire(sql, args)
        # Used only for an exact full-record scan by Core._required. The
        # container and SQLite native row/scalar values are immutable borrows.
        # A projection is not used for that shape; it keeps the safe owned API.
        if fields is not None:
            return tuple(stream.owned(row, fields) for row in stream.all())
        return tuple(stream.all())

    def one(self, sql, args):
        stream, fields = self.acquire(sql, args)
        return stream.owned(stream.at(0), fields)

    def all(self, sql, args):
        stream, fields = self.acquire(sql, args)
        return [stream.owned(row, fields) for row in stream.all()]

    def one_owned(self, sql, args):
        """One exact acquisition for an existing Inputs point-row owner."""
        stream, fields = self.acquire(sql, args, retain=False)
        return stream.owned(stream.at(0), fields)

    def all_owned(self, sql, args):
        """One exact acquisition for an existing Inputs complete/batch owner."""
        stream, fields = self.acquire(sql, args, retain=False)
        return [stream.owned(row, fields) for row in stream.all()]


class Inputs:
    def __init__(self, core, conn):
        core.remaining()
        self.c, self.raw = core, conn
        self.active = True
        self.heads, self.versions, self.tasks, self.worktrees = {}, {}, {}, {}
        self.bindings, self.complete_sets, self.meta = {}, {}, {}
        self.cells, self.indices, self.dependencies = {}, {}, {}
        self.values = OrderedDict()
        self.value_bytes = 0
        self.cell_number = 0
        self.queries = _QueryBank(self)
        self.counts = {'head_batches': 0, 'version_batches': 0, 'complete_sets': 0}
        if not conn.in_transaction:
            raise RuntimeError('Current proof inputs require an owned transaction')

    def check(self):
        self.c.remaining()
        if not self.active or not self.raw.in_transaction:
            raise RuntimeError('Current proof input segment has expired')

    def expire(self):
        self.active = False
        self.queries.expire()
        # The lexical view points to this owner. Drop the reverse reference so
        # an expired arena cannot retain Core/idle handles until cyclic GC.
        self.view = None
        for value in (self.heads, self.versions, self.tasks, self.worktrees,
                      self.bindings, self.complete_sets, self.meta, self.cells,
                      self.indices, self.dependencies, self.values): value.clear()
        self.value_bytes = 0

    def _value(self, mode, raw, interpret):
        """Private pure interpretation; callers still evaluate every predicate.

        Native JSON is borrowed only by audited non-mutating consumers. No
        comparison, permission, observation result or response belongs here.
        Eviction recomputes values; it never truncates a required evidence set.
        """
        self.check()
        key = (mode, raw)
        if key in self.values:
            self.values.move_to_end(key)
            return self.values[key][0]
        result = interpret()
        # Exact built-in scalars have no owned child graph. Charge the same
        # bytes as _owned_size without constructing its traversal machinery.
        cost = (sys.getsizeof(result) if type(result) in
                (str, bytes, int, float, bool, type(None)) else _owned_size(result))
        size = _owned_size(key) + cost
        self._retain(key, result, size)
        return result

    def _retain(self, key, result, size):
        # Resizing a cell replaces its charge; it must not count the old graph
        # twice or retain an uncharged oversize document.
        previous = self.values.pop(key, None)
        if previous is not None:
            self.value_bytes -= previous[1]
        if size <= 2 * 1024 * 1024:
            while self.values and (len(self.values) >= 256 or
                                   self.value_bytes + size > 2 * 1024 * 1024):
                self._evict_value()
            self.values[key] = (result, size)
            self.value_bytes += size

    def _evict_value(self):
        _, (value, cost) = self.values.popitem(last=False)
        self.value_bytes -= cost
        if type(value) is _NativeDocument:
            # No retained cell may keep an uncharged graph after its shared
            # anchor is evicted. Lexical borrowers may finish on scratch data,
            # exactly like the existing oversize/evicted-cell fallback.
            for cell in tuple(value.cells):
                entry = self.values.get(cell.key)
                if entry is not None and entry[0] is cell:
                    self.values.pop(cell.key)
                    self.value_bytes -= entry[1]

    def _native_retained(self, native):
        entry = self.values.get(native.key)
        return entry is not None and entry[0] is native

    def _cell(self, mode, raw, decoder, *, decoder_identity=None, share_document=False):
        # All access is private and lexical. This does not add a deadline check
        # to each projected field; existing call-site checks stay where they are.
        if not self.active or not self.raw.in_transaction:
            raise RuntimeError('Current proof input segment has expired')
        identity = decoder if decoder_identity is None else decoder_identity
        if type(raw) not in (str, bytes):
            # An invalid cell type must reach the original decoder, not fail
            # earlier in dictionary-key hashing. It is never retained.
            self.cell_number += 1
            return _DocumentCell(self, None, self.cell_number, raw, decoder, 0, share_document)
        key = (('cell', mode, identity), type(raw), raw)
        previous = self.values.get(key)
        if previous is not None:
            self.values.move_to_end(key)
            # Opting into parser sharing does not change the original cell
            # identity, including observers holding that exact private cell.
            if share_document:
                previous[0].share_document = True
            return previous[0]
        self.cell_number += 1
        base = _owned_size(key) + sys.getsizeof(_DocumentCell) + sys.getsizeof({})
        cell = _DocumentCell(self, key, self.cell_number, raw, decoder, base, share_document)
        self._retain(key, cell, base)
        return cell

    def _native_document(self, raw, decoder):
        """One parser graph for exact bytes/decoder in this existing phase.

        Facet programs and validation outcomes are NOT shared. Call sites must
        opt in only for an unchanged plain/strict pure parser. The original
        256-entry/2 MiB arena includes anchors, cell keys and scalar facets.
        """
        if not self.active or not self.raw.in_transaction:
            raise RuntimeError('Current proof native document has expired')
        key = ('native-document', decoder, type(raw), raw) if type(raw) in (str, bytes) else None
        if key is not None and key in self.values:
            self.values.move_to_end(key)
            return self.values[key][0]
        value = decoder(raw)
        if not self.active or not self.raw.in_transaction:
            raise RuntimeError('Current proof native document has expired')
        native = _NativeDocument(key, value, _owned_size(value))
        if key is not None:
            self._retain(key, native, _owned_size(key) + sys.getsizeof(native)
                         + sys.getsizeof(native.cells) + native.graph_size)
        return native

    def _cell_retained(self, cell):
        if cell.key is None:return False
        entry = self.values.get(cell.key)
        return entry is not None and entry[0] is cell

    def _resize_cell(self, cell):
        if self._cell_retained(cell):
            shared = cell.native is not None and self._native_retained(cell.native)
            self._retain(cell.key, cell, cell.base_size + (0 if shared else cell.graph_size))
            # Making room for the cell itself can evict its nearly-full anchor.
            # Re-charge/evict the graph before any retained value is returned.
            if shared and not self._native_retained(cell.native) and self._cell_retained(cell):
                self._retain(cell.key, cell, cell.base_size + cell.graph_size)

    def _json_owned(self, mode, raw, decoder):
        # The caller owns this result and may mutate it. Decoder identity is
        # explicit; distinct parsers and wrapper bytes never share a graph.
        return self._cell(mode, raw, decoder, share_document=True).export()

    def _required_rows(self, sql):
        # Same execute boundary as the original complete required-record scan.
        # No second unbounded copy in complete_sets, and no selection verdict.
        self.check()
        return self.queries.borrowed_all(sql, ())

    def _fixed_rows(self, sql, args):
        """Private raw rows for audited SQL with an existing literal LIMIT.

        Keep the exact SQL, overflow witness and ordering. Each consumer still
        checks its bound and applies owner/epoch filters in the original order.
        """
        self.check()
        operands = self._sql_operands(args)
        if operands is None:
            return self.queries.all(sql, args)
        key = (sql, operands, 'fixed-sql')
        if key not in self.complete_sets:
            self.complete_sets[key] = self.queries.all_owned(sql, args)
            self.counts['complete_sets'] += 1
        return self.complete_sets[key]

    def operands(self, mode, raw, decoder, *, share_document=False):
        # Existing call-site checks retain their original deadline positions.
        # Borrowed access checks lifetime without adding per-field clocks.
        if not self.active or not self.raw.in_transaction:
            raise RuntimeError('Current proof input segment has expired')
        return OperandVisit(self, mode, raw, decoder, share_document)

    def _document(self, mode, raw, decoder):
        if mode == 'source-strict-wrapper':
            # Proof wrappers belong to their evaluator, not to the retained
            # head arena. Every observation decodes its freshly acquired bytes.
            self.check()
            return decoder(raw)
        return self._value(('document', mode), raw, lambda: decoder(raw))

    def _digest(self, mode, raw, value, digest):
        return self._value(('digest', mode), raw, lambda: digest(value))

    def _dependency(self, filename, prepare):
        self.check()
        if filename not in self.dependencies:
            self.dependencies[filename] = prepare()
        return self.dependencies[filename]

    @staticmethod
    def _sql_operands(args):
        # SQLite's text affinity can distinguish integer/real arguments. Never
        # collapse them through Python tuple equality. Unsupported bind values
        # reach sqlite3 unchanged rather than failing first in key hashing.
        if not all(type(v) in (str, bytes, int, float, bool, type(None)) for v in args):
            return None
        return tuple((type(v), v) for v in args)

    def _one(self, sql, args):
        self.check()
        operands = self._sql_operands(args)
        if operands is None:
            return self.queries.one(sql, args)
        key = (sql, operands)
        if key not in self.cells:
            self.cells[key] = self.queries.one_owned(sql, args)
        return self.cells[key]

    def _multiplicities(self, rows, fields):
        self.check()
        key = (id(rows), tuple(fields))
        if key not in self.indices:
            index = {}
            for row in rows:
                index.setdefault(tuple(row[f] for f in fields), []).append(row)
            self.indices[key] = index
        return self.indices[key]

    def authorize(self, action, one, two, database, trigger):
        # SQLite invokes this even for previously prepared statements after
        # set_authorizer. No total_changes/mtime/SQL-text rollback detector.
        allowed = action in {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ,
                             sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}
        if action == sqlite3.SQLITE_PRAGMA:
            allowed = two is None and one in {'schema_version', 'table_info',
                'foreign_keys', 'journal_mode', 'synchronous', 'data_version'}
        if not self.active or not allowed:
            self.expire()
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    def bounded(self, sql, args, limit):
        # SQLite cells are immutable scalars. Only the returned containers need
        # ownership; decoded nested JSON is never exposed by these wrappers.
        return [dict(r) for r in self._bounded(sql, args, limit)]

    def _bounded(self, sql, args, limit):
        self.check()
        key = (sql, tuple(args), limit)
        if key not in self.complete_sets:
            rows = self.queries.all_owned(sql+' LIMIT ?', (*args, limit+1))
            # Keep the overflow row. The original consumer refuses before any
            # authorization filter; never turn a partial set into success.
            self.complete_sets[key] = rows
            self.counts['complete_sets'] += 1
        return self.complete_sets[key]

    def task(self, run):
        row = self._task(run)
        return dict(row) if row is not None else None

    def _task(self, run):
        self.check()
        if run not in self.tasks:
            self.tasks[run] = self.queries.one_owned('SELECT * FROM pm_task_runs WHERE task_run_id=?', (run,))
        return self.tasks[run]

    def worktree(self, identifier):
        row = self._worktree(identifier)
        return dict(row) if row is not None else None

    def _worktree(self, identifier):
        self.check()
        if identifier not in self.worktrees:
            self.worktrees[identifier] = self.queries.one_owned('SELECT * FROM pm_worktrees WHERE worktree_id=? AND active=1', (identifier,))
        return self.worktrees[identifier]

    def binding_rows(self, run):
        return [dict(r) for r in self._binding_rows(run)]

    def _binding_rows(self, run):
        self.check()
        if run not in self.bindings:
            self.bindings[run] = self.queries.all_owned(
                'SELECT * FROM pm_request_bindings WHERE task_run_id=? ORDER BY active_request_id LIMIT 65', (run,))
        return self.bindings[run]

    def metadata(self, plane):
        self.check()
        table = 'meta' if plane == 'durable' else 'continuity_meta'
        if plane not in self.meta:
            exists = self.raw.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
            self.meta[plane] = dict(self.raw.execute('SELECT key,value FROM '+table)) if exists else {}
        return dict(self.meta[plane])

    def prefetch_heads(self, keys):
        self.check()
        missing = sorted(set(tuple(k) for k in keys)-self.heads.keys())
        for start in range(0, len(missing), 128):
            self.c.remaining(); group = missing[start:start+128]
            sql = ('SELECT * FROM pm_records WHERE kind=? AND record_id=?' if len(group) == 1 else
                   'SELECT * FROM pm_records WHERE '+ ' OR '.join('(kind=? AND record_id=?)' for _ in group))
            found = {(r['kind'], r['record_id']): r for r in self.queries.all_owned(sql, tuple(x for k in group for x in k))}
            for key in group: self.heads[key] = found.get(key)
            self.counts['head_batches'] += 1
        current = [(*key, self.heads[key]['current_version']) for key in missing if self.heads[key] is not None]
        self.prefetch_versions(current)

    def prefetch_versions(self, keys):
        self.check()
        missing = sorted(set(tuple(k) for k in keys)-self.versions.keys())
        for start in range(0, len(missing), 128):
            self.c.remaining(); group = missing[start:start+128]
            sql = ('SELECT * FROM pm_versions WHERE kind=? AND record_id=? AND version=?' if len(group) == 1 else
                   'SELECT * FROM pm_versions WHERE '+ ' OR '.join('(kind=? AND record_id=? AND version=?)' for _ in group))
            found = {(r['kind'], r['record_id'], r['version']): r for r in self.queries.all_owned(sql, tuple(x for k in group for x in k))}
            for key in group: self.versions[key] = found.get(key)
            self.counts['version_batches'] += 1

    def add_versions(self, rows):
        self.check()
        for row in rows:
            self.versions[(row['kind'],row['record_id'],row['version'])]=dict(row)

    def head_rows(self, kind, identifier, version):
        head, row = self._head_rows(kind, identifier, version)
        return (dict(head) if head is not None else None,
                dict(row) if row is not None else None)

    def _version(self, key):
        self.prefetch_versions([key])
        return self.versions[tuple(key)]

    def _head_rows(self, kind, identifier, version):
        self.prefetch_heads([(kind, identifier)])
        head = self.heads[(kind, identifier)]
        if head is None: return None, None
        key = (kind, identifier, version or head['current_version'])
        self.prefetch_versions([key])
        return head, self.versions[key]


class ReadView:
    """A capability to consume current raw inputs, not to mutate or commit."""
    def __init__(self, inputs): object.__setattr__(self, 'read_inputs', inputs)

    def __getattr__(self, name):
        self.read_inputs.check()
        if name in {'commit', 'rollback', 'close', 'cursor', 'executescript',
                    'executemany', 'set_authorizer', 'set_trace_callback'}:
            raise RuntimeError('Read input segment cannot change its connection')
        return getattr(self.read_inputs.raw, name)

    def __setattr__(self, name, value):
        raise RuntimeError('Read input segment cannot change connection authority')

    def execute(self, sql, args=()):
        self.read_inputs.check()
        return self.read_inputs.raw.execute(sql, args)
