# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Public discovery projection; internal store metadata is never a tool payload."""
import json

PUBLIC_KEYS = frozenset({
    'schema_version', 'skill_version', 'pm_project_id', 'pm_store_epoch',
    'pm_store_path', 'pm_storage_profile', 'pm_min_writer_version',
    'pm_migration_state', 'pm_migration_id', 'pm_migration_v8_id',
    'pm_request_foundation', 'pm_min_writer_protocol',
})


def public_pair(pair, need):
    """Keep identity/migration diagnostics, without mutating the observed pair.

    Do not blacklist individual secrets: future internal keys must stay private
    by default. Oversized required public values fail explicitly, never truncate.
    """
    result = {}
    for plane, metadata in pair.items():
        if metadata is None:
            result[plane] = None
            continue
        values = {key: metadata[key] for key in sorted(PUBLIC_KEYS) if key in metadata}
        need(all(isinstance(value, str) and len(value.encode('utf-8')) <=
                 (4096 if key == 'pm_store_path' else 256) for key, value in values.items()),
             'CONTEXT_INCOMPLETE', 'Public store metadata is malformed or exceeds discovery limits.')
        need(len(json.dumps(values, ensure_ascii=False).encode('utf-8')) <= 8192,
             'CONTEXT_INCOMPLETE', 'Public store metadata exceeds the discovery response limit.')
        result[plane] = values
    return result
