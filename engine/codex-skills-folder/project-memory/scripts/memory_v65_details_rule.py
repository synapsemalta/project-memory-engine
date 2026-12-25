# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""A required decision/constraint seen only as a summary must be read in full before it is changed.

Compact recovery lists required decisions/constraints as summaries. The context
registered for that reply records which ones; expand_records records which were
then delivered in full. A source write that changes, deletes or supersedes a
summary-only record is refused until its complete record has been fetched in the
same context chain. Pure helpers: no store access.
"""
KINDS = ('decision', 'constraint')
CODE = 'DETAILS_REQUIRED'


def summary_refs(data):
    """Refs of required records delivered only as summaries in a compact recovery reply."""
    if not isinstance(data, dict) or not data.get('required_representation'):
        return []
    return [{'kind': item['kind'], 'id': item['id']} for item in data.get('required', [])
            if isinstance(item, dict) and item.get('kind') in KINDS]


def with_expanded(observation, refs):
    """Return observation['expanded_refs'] merged with newly delivered complete records."""
    seen = {(r['kind'], r['id']) for r in observation.get('expanded_refs', [])}
    seen |= {(r['kind'], r['id']) for r in refs if r.get('kind') in KINDS}
    return [{'kind': kind, 'id': rid} for kind, rid in sorted(seen)]


def unread(observation, kind, record_id):
    """True when this record was delivered only as a summary and not fetched in full since."""
    if kind not in KINDS or not isinstance(observation, dict):
        return False
    held = {(r['kind'], r['id']) for r in observation.get('required_summary_refs', [])}
    seen = {(r['kind'], r['id']) for r in observation.get('expanded_refs', [])}
    return (kind, record_id) in held and (kind, record_id) not in seen


def message(record_id):
    return ('Fetch the full record of ' + str(record_id) + ' with expand_records, then use the '
            'returned context_id, before changing, replacing or deleting it.')
