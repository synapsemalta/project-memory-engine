# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Read-only version observations and compatibility reporting for the M1 probe."""
from __future__ import annotations
import hashlib
from datetime import datetime
import json
import os
import platform
import plistlib
from pathlib import Path
import subprocess
import sys
from memory_v65_adapter_base import CAPABILITIES


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                          allow_nan=False, separators=(',', ':')).encode('utf-8')).hexdigest()


def installed_versions(app_bundle=None, cli_binary=None):
    result = {'app': {'version': None, 'source': 'unknown'},
              'cli': {'version': None, 'source': 'unknown'},
              'active_runtime_version': None}
    if app_bundle:
        try:
            path = Path(app_bundle)/'Contents/Info.plist'
            if path.stat().st_size > 1048576:
                raise ValueError('oversized plist')
            value = plistlib.loads(path.read_bytes())
            if value.get('CFBundleIdentifier') != 'com.openai.codex':
                raise ValueError('not the Codex bundle')
            result['app'] = {'version': value.get('CFBundleShortVersionString'),
                             'build': value.get('CFBundleVersion'),
                             'source': 'installed_bundle_plist_not_running_process'}
        except (OSError, ValueError, plistlib.InvalidFileException):
            result['app']['reason'] = 'bundle_unavailable_or_unrecognised'
    if cli_binary:
        try:
            # 6.6.5 Windows build 3 (W15): an empty stdin, never a caller's pipe.
            output = subprocess.run([str(cli_binary), '--version'], check=True,
                                    capture_output=True, text=True, timeout=3,
                                    stdin=subprocess.DEVNULL,
                                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)
                                    if os.name == 'nt' else 0)
            text = output.stdout.strip()
            if not text.startswith('codex-cli ') or len(text) > 256:
                raise ValueError('unrecognised CLI output')
            result['cli'] = {'version': text[len('codex-cli '):],
                             'source': 'installed_binary_version_not_running_process'}
        except (OSError, ValueError, subprocess.SubprocessError):
            result['cli']['reason'] = 'cli_version_unavailable'
    return result


def _process_row(pid):
    # Only process ancestry, executable paths and start times; never arguments
    # or environment. Host restrictions produce an explicit unavailable result.
    result=subprocess.run(['/bin/ps','-p',str(pid),'-o','pid=,ppid=,lstart=,comm='],
                          check=True,capture_output=True,text=True,timeout=2,
                          env={**os.environ,'LC_ALL':'C'},stdin=subprocess.DEVNULL)
    parts=result.stdout.strip().split(None,7)
    if len(parts)!=8 or int(parts[0])!=pid:
        raise ValueError('process_identity_unavailable')
    return {'pid':pid,'ppid':int(parts[1]),'started_at':
            datetime.strptime(' '.join(parts[2:7]),'%a %b %d %H:%M:%S %Y').timestamp(),
            'executable':parts[7]}


def active_versions(start_pid=None, *, process_reader=None):
    """Observe this caller's Codex ancestry, refusing ambiguous or changed files.

    Versions come from the running processes' files, not a transcript header or
    a different installed app. This is local observation, not memory attestation.
    """
    read=process_reader or _process_row
    result={'available':False,'reason':'codex_ancestry_not_observed','processes':[],
            'app_version':None,'cli_version':None,
            'scope':'Process ancestry and unchanged pre-start files; not in-memory binary attestation.'}
    try:
        pid=os.getpid() if start_pid is None else start_pid
        seen=set();rows=[]
        for _ in range(12):
            if pid<=1 or pid in seen:break
            seen.add(pid);row=read(pid);rows.append(row);pid=row['ppid']
        cli=next((r for r in rows if '/Contents/Resources/codex-cli/' in r['executable']
                  and Path(r['executable']).name=='codex'),None)
        if cli is None:return result
        bundle=Path(cli['executable'].split('/Contents/Resources/codex-cli/',1)[0])
        app=next((r for r in rows if Path(r['executable']).parent==bundle/'Contents/MacOS'),None)
        if app is None:return result
        result['processes']=[app,cli]
        plist=bundle/'Contents/Info.plist'
        for row,path in ((app,plist),(app,Path(app['executable'])),(cli,Path(cli['executable']))):
            if path.stat().st_mtime>row['started_at']:
                result['reason']='runtime_files_changed_since_process_start';return result
        versions=installed_versions(bundle,cli['executable'])
        if any(read(row['pid'])!=row for row in (app,cli)):
            result['reason']='runtime_changed_during_observation';return result
        result.update(app_version=versions['app']['version'],cli_version=versions['cli']['version'])
        result['available']=bool(result['app_version'] and result['cli_version'])
        result['reason']=None if result['available'] else 'runtime_version_unavailable'
        return result
    except (OSError,ValueError,subprocess.SubprocessError) as error:
        result['reason']='process_observation_'+type(error).__name__
        return result


def fingerprint(adapter_version, versions, config_observations=None, recorded_cli_version=None,
                active=None, integration_hashes=None):
    # config_observations contains only the numeric capacity policy, not a whole
    # TOML file, command string, environment or credential-bearing MCP config.
    policy = {}
    for index, observation in enumerate(config_observations or []):
        limits = observation.get('limits') or {}
        policy[str(index)] = {key: value for key, value in limits.items()
                             if key in ('model_auto_compact_token_limit',
                                        'model_auto_compact_token_limit_scope',
                                        'model_context_window', 'model')}
    active=active or {}
    data = {'contract_version': 1, 'host': 'codex', 'adapter_version': adapter_version,
            'installed_versions': versions, 'recorded_transcript_cli_version': recorded_cli_version,
            'active_versions':{k:active.get(k) for k in ('available','app_version','cli_version','reason')},
            'platform': {'system': platform.system(), 'release': platform.release(),
                         'machine': platform.machine()},
            'interpreter': {'path': sys.executable, 'version': platform.python_version()},
            'observed_capacity_config_sha256': digest(policy),
            'integration_config_hashes':integration_hashes or {},
            'integration_config_observation':'file_hashes_only' if integration_hashes else 'unavailable'}
    return {'sha256': digest(data), 'components': data}


def health_report(current_fingerprint, *, meter=None, previous_fingerprint=None):
    states = {name: {'state': 'unknown'} for name in CAPABILITIES}
    if meter is not None:
        states['meter'] = {'state': 'unverified' if meter.get('available') else 'unavailable',
                           'numeric_read_observed': bool(meter.get('available')),
                           'fresh': bool(meter.get('fresh')), 'reason': meter.get('reason')}
    changed = bool(previous_fingerprint and previous_fingerprint != current_fingerprint['sha256'])
    return {'prototype': 'compat-read-only', 'fingerprint': current_fingerprint,
            'fingerprint_changed': changed, 'capabilities': states,
            'native_qualification': False, 'automatic_checkpointing_verified': False,
            'current_turn_identity_verified': False,
            'scope': 'Local numeric/config/version observations only; no store opened or changed.',
            'limitations': ['Installed versions are not attestation of the running desktop process.',
                            'A transcript header may describe an older writer after a restart.',
                            'Parsing and sanity checks do not prove unchanged token semantics.',
                            'Hook execution, delivery and checkpoint readback require the S2 test.']}
