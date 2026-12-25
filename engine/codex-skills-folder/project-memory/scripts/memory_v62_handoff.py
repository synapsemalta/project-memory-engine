# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Fail-closed, source-bound activation for the optional M3 worker handoff.

Prepare file evidence before acquiring any database guard. Resolution can then
use the caller's fresh SQLite transaction. The boolean is only a request;
release evidence is external to the source bundle and ships with no entries.
The disposable experiment issuer lives in release-tests, never in CLI/MCP code.
"""
import hashlib
import json
import platform
from pathlib import Path
import re
import tempfile
import types
import sys
import weakref


_DIRECTORY = Path(__file__).resolve().parent
_HEX = re.compile(r'^[0-9a-f]{64}$')
_SEAL = object()


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _sha(value):
    return hashlib.sha256(value).hexdigest()


def _strict_json(raw):
    def pairs(values):
        result = {}
        for key, value in values:
            if key in result:
                raise ValueError('duplicate field')
            result[key] = value
        return result
    def invalid(value):
        raise ValueError('nonfinite number')
    return json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid)


def _source_binding():
    files = sorted(p for p in _DIRECTORY.iterdir() if p.suffix in {'.py', '.sh', '.ps1'})
    if not files or any(p.is_symlink() or not p.is_file() for p in files):
        raise ValueError('invalid source bundle')
    members = [{'path': p.name, 'sha256': _sha(p.read_bytes())} for p in files]
    policy = _DIRECTORY / 'handoff_numerical_policy.json'
    if policy.is_symlink():
        raise ValueError('invalid numerical policy')
    return {'runtime_sha256': _sha(_canonical(members).encode()),
            'numerical_policy_sha256': _sha(policy.read_bytes())}


def _observe(engine, *, binding=None, conn=None):
    """Hash and read files first, then observe the durable writer's policy."""
    binding = _source_binding() if binding is None else binding
    profile = engine.profile()
    parallel = (engine.interface.get('jobs') or {}).get('embedding_parallelism', 1)
    if type(parallel) is not int or parallel not in (1, 2):
        raise ValueError('unsupported worker limit')
    if conn is None:
        with engine.connection() as current:
            meta = dict(current.execute("SELECT key,value FROM meta WHERE key IN ('pm_storage_profile','pm_durability')"))
            sqlite_source = current.execute('SELECT sqlite_source_id()').fetchone()[0]
    else:
        meta = dict(conn.execute("SELECT key,value FROM meta WHERE key IN ('pm_storage_profile','pm_durability')"))
        sqlite_source = conn.execute('SELECT sqlite_source_id()').fetchone()[0]
    # pm_durability is the policy actually used by Core.connection(write=True),
    # unlike synchronous on this read-only connection (a connection default).
    durability = meta.get('pm_durability', engine.interface.get('durability', 'FULL'))
    if meta.get('pm_storage_profile') != profile or durability not in {'FULL', 'NORMAL'}:
        raise ValueError('unresolved storage policy')
    return {**binding, 'storage_profile': profile, 'durability': durability,
            'worker_limit': parallel,
            'environment': {'system': platform.system(), 'release': platform.release(),
                            'machine': platform.machine(), 'python': platform.python_version(),
                            'python_build': list(platform.python_build()), 'sqlite_source_id': sqlite_source}}


class _ExperimentPermit:
    """Opaque capability; only the disposable test harness constructs this."""
    def __init__(self, seal, engine, binding, plan_id, plan_sha256, expires_at_ms):
        if seal is not _SEAL:
            raise ValueError('invalid experimental permit issuer')
        self.engine = weakref.ref(engine)
        self.root = str(engine.project_root.resolve())
        self.binding = binding
        self.plan_id = plan_id
        self.plan_sha256 = plan_sha256
        self.expires_at_ms = expires_at_ms
        self.active = True


# Core deliberately reloads extension modules. Preserve only opaque capability
# identity across reloads of this exact source directory; never serialized state.
_state_name = "_pm62_handoff_capability_" + _sha(str(_DIRECTORY).encode())
_state = sys.modules.setdefault(_state_name, types.ModuleType(_state_name))
if hasattr(_state, "permit_type"):
    _ExperimentPermit = _state.permit_type
    _SEAL = _state.seal
else:
    _state.permit_type = _ExperimentPermit
    _state.seal = _SEAL


def _experimental(engine, observed, now):
    permit = getattr(engine, '_handoff_experiment_permit', None)
    if type(permit) is not _ExperimentPermit:
        return None
    root = engine.project_root.resolve()
    temporary = Path(tempfile.gettempdir()).resolve()
    if (not permit.active or permit.engine() is not engine or str(root) != permit.root
            or root == temporary or temporary not in root.parents
            or permit.binding != observed or type(permit.expires_at_ms) is not int
            or now >= permit.expires_at_ms or not isinstance(permit.plan_id, str)
            or not permit.plan_id.strip() or not _hash(permit.plan_sha256)):
        return None
    return {'kind': 'disposable_experiment', 'plan_id': permit.plan_id,
            'plan_sha256': permit.plan_sha256, 'expires_at_ms': permit.expires_at_ms,
            'binding': observed, 'native_certified': False}


def _hash(value):
    return isinstance(value, str) and _HEX.fullmatch(value) is not None


def _valid_entry(entry):
    keys = {'qualification_id', 'runtime_sha256', 'numerical_policy_sha256',
            'storage_profile', 'durability', 'worker_limits', 'environment', 'status',
            'valid_from_ms', 'expires_at_ms', 'evidence_sha256', 'review'}
    if not isinstance(entry, dict) or set(entry) != keys:
        return False
    limits = entry['worker_limits']
    environment = entry['environment']
    review = entry['review']
    return (isinstance(entry['qualification_id'], str) and bool(entry['qualification_id'].strip())
            and all(_hash(entry[k]) for k in ('runtime_sha256', 'numerical_policy_sha256', 'evidence_sha256'))
            and entry['storage_profile'] in ('local-direct', 'offline-copy')
            and entry['durability'] in ('FULL', 'NORMAL')
            and isinstance(limits, list) and bool(limits)
            and all(type(v) is int and v in (1, 2) for v in limits) and len(set(limits)) == len(limits)
            and isinstance(environment, dict)
            and set(environment) == {'system', 'release', 'machine', 'python', 'python_build', 'sqlite_source_id'}
            and all(isinstance(environment[k], str) and environment[k] and '*' not in environment[k]
                    for k in ('system', 'release', 'machine', 'python', 'sqlite_source_id'))
            and isinstance(environment['python_build'], list) and len(environment['python_build']) == 2
            and all(isinstance(v, str) and v and '*' not in v for v in environment['python_build'])
            and entry['status'] in ('qualified', 'revoked')
            and type(entry['valid_from_ms']) is int and type(entry['expires_at_ms']) is int
            and 0 <= entry['valid_from_ms'] < entry['expires_at_ms']
            and isinstance(review, dict) and set(review) == {'disposition', 'reference'}
            and review['disposition'] in ('approved', 'pending', 'rejected')
            and isinstance(review['reference'], str) and bool(review['reference'].strip()))


def prepare(engine):
    """Return a per-call resolver after fresh file reads outside database guards.
    It contains no effective authority. Actual policy and permit validity are
    checked on invocation; callers must not retain it for a later API call.
    """
    jobs = engine.interface.get('jobs') or {}
    requested = jobs.get('completion_claim_handoff', False) if isinstance(jobs, dict) else None
    result = {'requested': requested is True, 'effective': False, 'reason': 'not_requested',
              'source': None, 'profile': engine.profile(), 'qualification_scope': None}
    if type(requested) is not bool:
        result['reason'] = 'invalid_requested_value'
        return lambda conn=None: dict(result)
    if not requested:
        return lambda conn=None: dict(result)
    try:
        manifest_path = _DIRECTORY / 'handoff_qualification.json'
        if manifest_path.is_symlink():
            raise ValueError('symlink manifest')
        raw = manifest_path.read_bytes()
        result['source'] = {'manifest_sha256': _sha(raw)}
        manifest = _strict_json(raw)
        if (not isinstance(manifest, dict) or set(manifest) != {'manifest_version', 'qualified_profiles'}
                or type(manifest['manifest_version']) is not int or manifest['manifest_version'] != 1
                or not isinstance(manifest['qualified_profiles'], list)
                or not all(_valid_entry(e) for e in manifest['qualified_profiles'])):
            raise ValueError('invalid manifest')
        entries = manifest['qualified_profiles']
        if len({e['qualification_id'] for e in entries}) != len(entries):
            raise ValueError('duplicate qualification')
    except FileNotFoundError:
        result['reason'] = 'qualification_missing'
        return lambda conn=None: dict(result)
    except (OSError, ValueError, TypeError, KeyError):
        result['reason'] = 'qualification_malformed'
        return lambda conn=None: dict(result)
    permit = getattr(engine, '_handoff_experiment_permit', None)
    if not entries and type(permit) is not _ExperimentPermit:
        result['reason'] = 'no_qualified_profiles'
        return lambda conn=None: dict(result)
    try:
        binding = _source_binding()
    except Exception:
        result['reason'] = 'qualification_binding_unavailable'
        return lambda conn=None: dict(result)
    def finish(conn=None):
        return _finish(engine, dict(result), entries, binding, conn)
    return finish


def _finish(engine, result, entries, binding, conn):
    try:
        observed = _observe(engine, binding=binding, conn=conn)
        result['source'].update({k: observed[k] for k in ('runtime_sha256', 'numerical_policy_sha256')})
        result['qualification_scope'] = {'resolved': observed, 'native_certified': False}
        now = engine.now()
        experimental = _experimental(engine, observed, now)
        if experimental is not None:
            result.update(effective=True, reason='disposable_experiment', qualification_scope=experimental)
            return result
        reason = 'no_matching_qualification'
        for entry in entries:
            if any(entry[k] != observed[k] for k in
                   ('runtime_sha256', 'numerical_policy_sha256', 'storage_profile', 'durability', 'environment')):
                continue
            if observed['worker_limit'] not in entry['worker_limits']:
                continue
            if entry['status'] == 'revoked':
                reason = 'qualification_revoked'
                continue
            if entry['review']['disposition'] != 'approved':
                reason = 'qualification_unreviewed'
                continue
            if not entry['valid_from_ms'] <= now < entry['expires_at_ms']:
                reason = 'qualification_outside_validity'
                continue
            result.update(effective=True, reason='qualified', qualification_scope={
                'kind': 'release_evidence', 'qualification_id': entry['qualification_id'],
                'evidence_sha256': entry['evidence_sha256'], 'review': entry['review'],
                'resolved': observed, 'worker_limits': entry['worker_limits'], 'native_certified': False})
            return result
        result['reason'] = reason
    except Exception:
        # Failure to observe a current exact tuple never enables an optimization.
        result['reason'] = 'qualification_binding_unavailable'
    return result


def resolve(engine):
    """Fresh independent resolution for workers and other existing callers."""
    return prepare(engine)()
