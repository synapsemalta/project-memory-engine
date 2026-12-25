# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Bounded, read-only meter references from a verified release evidence bundle.

References establish only the named interface dependencies. Local hook/SDK/save
evidence is still required; a reference never grants permissions or qualifies an
entire current host, project, or recovery lifecycle.
"""
import hashlib
import json
from pathlib import Path
import re

READER_FILES=('memory_v65_adapter_base.py','memory_v65_adapter_codex.py','memory_v65_meter.py')
FORMAT='pm650-meter-reference-v1'


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,
        allow_nan=False,separators=(',',':')).encode()).hexdigest()


def reader_digest(directory=None):
    directory=Path(directory) if directory else Path(__file__).parent
    values={}
    try:
        for name in READER_FILES:
            with (directory/name).open('rb') as stream:raw=stream.read(1048577)
            if len(raw)>1048576:return None
            values[name]=hashlib.sha256(raw).hexdigest()
    except OSError:return None
    return digest(values)


def meter_dependencies(fingerprint):
    """Project paths/approval policy do not change the host's token field units.

    Changes to host versions, parser bytes, adapter/engine, Python or platform
    invalidate the reference. Binding/delivery always need local evidence.
    """
    try:
        if not isinstance(fingerprint,dict):return None
        c=fingerprint['components']
        if not isinstance(c,dict):return None
        if digest(c)!=fingerprint['sha256'] or c.get('host')!='codex' or type(c.get('contract_version')) is not int or c['contract_version']!=1:return None
        active=c['active_versions']
        if not isinstance(active,dict) or not isinstance(c.get('platform'),dict) or not isinstance(c.get('interpreter'),dict):return None
        if active.get('available') is not True:return None
        value={'contract':'codex-meter-dependencies-v1','host':'codex',
            'app_version':active['app_version'],'cli_version':active['cli_version'],
            'engine_version':c['engine_version'],'adapter_version':c['adapter_version'],
            'platform':{k:c['platform'][k] for k in ('system','release','machine')},
            'python_version':c['interpreter']['version'],'reader_sha256':c['meter_reader_sha256']}
        strings=[value[k] for k in ('app_version','cli_version','engine_version','adapter_version','python_version')]
        strings+=list(value['platform'].values())
        if not all(isinstance(x,str) and 0<len(x)<=128 for x in strings):return None
        if not isinstance(value['reader_sha256'],str) or not re.fullmatch('[0-9a-f]{64}',value['reader_sha256']):return None
        return value
    except (KeyError,TypeError,ValueError,UnicodeError,RecursionError):return None


def reference_for_meter(fingerprint,path):
    expected=meter_dependencies(fingerprint)
    if expected is None:return None,'current_meter_dependencies_unknown'
    try:
        with Path(path).open('rb') as stream:raw=stream.read(32769)
        if len(raw)>32768:return None,'reference_oversized'
        value=json.loads(raw)
        if not isinstance(value,dict) or value.get('format')!=FORMAT:return None,'reference_format_unknown'
        checksum=value.get('sha256')
        if checksum!=digest({k:v for k,v in value.items() if k!='sha256'}):return None,'reference_integrity_mismatch'
        entries=value.get('entries')
        if not isinstance(entries,list) or len(entries)>32:return None,'reference_entries_invalid'
        for entry in entries:
            if not isinstance(entry,dict) or entry.get('dependencies')!=expected:continue
            proof=entry.get('proof') or {}
            if not isinstance(proof,dict):continue
            if (entry.get('capability')!='meter' or entry.get('coverage')!='native_disposable_single_cycle' or
                not all(isinstance(proof.get(k),str) and re.fullmatch('[0-9a-f]{64}',proof[k])
                    for k in ('audit_sha256','trace_sha256','candidate_manifest_sha256'))):continue
            return {'dependency_sha256':digest(expected),'proof':proof,
                'reference_sha256':checksum,'scope':'Compatible numeric interface reference; local use must still be observed.',
                'native_host_qualified':False},None
        return None,'no_matching_native_meter_reference'
    except FileNotFoundError:return None,'reference_not_installed'
    except (OSError,UnicodeError,ValueError,TypeError,RecursionError):return None,'reference_unavailable_or_invalid'
