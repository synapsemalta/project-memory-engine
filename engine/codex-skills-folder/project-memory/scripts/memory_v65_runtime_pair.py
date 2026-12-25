# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Receipt-bound observations of the command-hook and native MCP runtimes.

A shared dependency digest never qualifies either runtime by itself. Each pair
retains both complete fingerprint digests and both interpreters. Public API
JSON cannot provide the native receipt or command-path observations used here.
"""
import copy
import json
import re
from memory_v65_compat import digest

FORMAT = 'pm650-runtime-pair-v1'
KEYS = {'format', 'hook_fingerprint_sha256', 'mcp_fingerprint_sha256',
        'shared_dependencies_sha256', 'hook_interpreter', 'mcp_interpreter', 'sha256'}


def sha(value):
    return isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value) is not None


def interpreter(value):
    return (type(value) is dict and set(value) == {'path', 'version'}
        and all(isinstance(value[k], str) and 0 < len(value[k]) <= 4096 for k in value))


def engine_version():
    # The running engine's own version: a literal here silently broke Codex
    # hook/MCP pairing whenever the release number changed.
    from memory_v62 import VERSION
    return VERSION


def shared(fingerprint):
    try:
        if type(fingerprint) is not dict or set(fingerprint) != {'sha256', 'components'}:
            return None
        c = fingerprint['components']
        if (type(c) is not dict or not sha(fingerprint['sha256']) or digest(c) != fingerprint['sha256']
                or type(c.get('contract_version')) is not int or c['contract_version'] != 1
                or c.get('host') != 'codex' or c.get('engine_version') != engine_version()
                or not isinstance(c.get('adapter_version'), str) or not c['adapter_version']
                or not interpreter(c.get('interpreter'))
                or len(json.dumps(c, ensure_ascii=False).encode()) > 32768):
            return None
        # Every other dependency, including unknown future fields, is retained.
        return digest({k: v for k, v in c.items() if k != 'interpreter'})
    except (TypeError, ValueError, RecursionError, UnicodeError):
        return None


def create(hook, mcp):
    dependencies = shared(hook)
    if dependencies is None or dependencies != shared(mcp):
        return None
    value = {'format': FORMAT, 'hook_fingerprint_sha256': hook['sha256'],
        'mcp_fingerprint_sha256': mcp['sha256'], 'shared_dependencies_sha256': dependencies,
        'hook_interpreter': copy.deepcopy(hook['components']['interpreter']),
        'mcp_interpreter': copy.deepcopy(mcp['components']['interpreter'])}
    value['sha256'] = digest(value)
    return value


def matches(value, current, role, peer=None):
    """Validate one current role and, when known, the other observed role."""
    try:
        dependencies = shared(current)
        if (role not in ('hook', 'mcp') or dependencies is None or type(value) is not dict
                or set(value) != KEYS or value['format'] != FORMAT
                or not all(sha(value[k]) for k in ('hook_fingerprint_sha256', 'mcp_fingerprint_sha256', 'shared_dependencies_sha256', 'sha256'))
                or not all(interpreter(value[k]) for k in ('hook_interpreter', 'mcp_interpreter'))
                or digest({k: v for k, v in value.items() if k != 'sha256'}) != value['sha256']
                or value['shared_dependencies_sha256'] != dependencies
                or value[role + '_fingerprint_sha256'] != current['sha256']
                or value[role + '_interpreter'] != current['components']['interpreter']):
            return False
        other = 'mcp' if role == 'hook' else 'hook'
        return peer is None or (shared(peer) == dependencies
            and value[other + '_fingerprint_sha256'] == peer['sha256']
            and value[other + '_interpreter'] == peer['components']['interpreter'])
    except (TypeError, KeyError, ValueError, RecursionError):
        return False


def align_health(rows, current, commands):
    """Project stored hook evidence onto the exact observed MCP role, read-only.

    Later failures retain precedence. A pairing whose hook or server changed is
    historical evidence only. No row or qualification is persisted by this read.
    """
    current_sha = current['sha256']; result = []; linked = set()
    for original in rows:
        row = dict(original); raw = row.pop('proof_json', None); pair = None; intact = False
        if isinstance(raw, str) and len(raw.encode()) <= 16384:
            try:
                proof = json.loads(raw)
                pair = proof.get('runtime_pair') if type(proof) is dict else None
                intact = type(proof) is dict
            except (ValueError, TypeError, RecursionError):
                pass
        command = commands.get(row['fingerprint_sha256'])
        paired = (command is not None and matches(pair, current, 'mcp', command))
        failure = (row['state'] not in ('qualified', 'verified_in_use') and command is not None
            and shared(current) is not None and shared(command) == shared(current))
        if paired or failure:
            row['source_fingerprint_sha256'] = row['fingerprint_sha256']
            row['fingerprint_sha256'] = current_sha
            if paired:
                linked.add(command['sha256'])
                row['runtime_pair_sha256'] = pair['sha256']
        elif row['fingerprint_sha256'] == current_sha and (pair is not None or not intact):
            row.update(state='reverify_required', reason='runtime_pair_changed_or_unobserved')
        elif row['fingerprint_sha256'] == current_sha and commands and current_sha not in commands:
            row.update(state='reverify_required', reason='hook_runtime_changed')
        result.append(row)
    # Duplicate exact rows can arrive through both current and hook lookups.
    unique = {row['rowid']: row for row in result}
    return sorted(unique.values(), key=lambda r: (r['observed_ms'], r['rowid']), reverse=True), sorted(linked)
