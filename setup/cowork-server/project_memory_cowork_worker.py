# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""One isolated API2 invocation against an activated project's own engine."""
from __future__ import annotations
import contextlib
import copy
import importlib.util
import os
from pathlib import Path
import signal
import sys
from project_memory_cowork_protocol import (MAX_REQUEST_BYTES,BACKGROUND_OPERATION,canonical,encode_result,failure,
    valid_background_request,validate_call)
from project_memory_cowork_roots import HOSTS,RootRegistry,RootDenied,Snapshot,parse,safe_path

WINDOWS_WORKER=os.name=='nt'
ISOLATED_WORKER=False
BACKGROUND='memory_v65_background.py'


class Discard:
    def write(self,value):return len(value)
    def flush(self):pass
    def isatty(self):return False


def health_finalizer(envelope,snapshot):
    from memory_v65_adapter_cowork import current
    from memory_v65_mcp_health import attach_report
    finalized=[False]
    def finish(result,*,maximum_bytes=None):
        finalized[0]=True
        operation=envelope['operation']
        if operation in {'prepare_context','recovery_package','recovery_end'}:return result
        # A caller may inspect another host's stored health. Never substitute
        # this Cowork transport's observations for that host's capability state.
        if operation=='health_status' and result.get('data',{}).get('observed_host')!='cowork':return result
        try:
            report=envelope['health_report']['report']
            expected=envelope['health_report']['fingerprint_sha256']
            if expected is not None and current(snapshot.root)['fingerprint']['sha256']!=expected:
                report={'available':False,'state':'reverify_required','reason':'integration_changed_during_call',
                    'automatic_checkpointing':'unverified','identity_exact':False,
                    'continuous_monitoring':False,'native_host_qualified':False}
            effective=copy.deepcopy(envelope['request'])
            if maximum_bytes is not None:
                effective['budget']={**(effective.get('budget') or {}),'max_bytes':maximum_bytes}
            changed=attach_report(result,report,operation,effective)
            if maximum_bytes is not None and len(canonical(changed).encode())>maximum_bytes:return result
            return changed
        except Exception:
            # A diagnostic failure cannot discard an already committed receipt.
            # The next explicit health call can recheck; no late bytes are added.
            return result
    return finish,finalized


def run_background(snapshot,request):
    """6.7.1 (F65): the project's background chores; Cowork has no hooks to start them.

    Started exactly as a hook starts them, by the approved engine's own kick (its due time,
    settings, stamp and lock), but the run happens here: in this contained worker, from the
    approved snapshot, never from the project folder and never as a detached process."""
    path=snapshot.scripts/BACKGROUND
    if not path.is_file():return {'ok':True,'data':{'background':'unsupported'}}
    spec=importlib.util.spec_from_file_location('pm_cowork_background',path)
    module=importlib.util.module_from_spec(spec);sys.modules[spec.name]=module;spec.loader.exec_module(module)
    if not all(callable(getattr(module,name,None)) for name in ('kick','_spawn','drain')):
        return {'ok':True,'data':{'background':'unsupported'}}
    ran=[]
    def here(memory,reason):
        try:module._lower_priority()
        except Exception:pass
        ran.append(module.drain(memory,reason=reason))
    module._spawn=here
    started=module.kick(str(snapshot.root/'project_memory'),request['reason'])
    outcome=ran[0] if ran and type(ran[0]) is str and 0<len(ran[0])<=64 else ('started' if started else 'not_started')
    return {'ok':True,'data':{'background':outcome}}


def execute(envelope):
    request=envelope.get('request') if type(envelope) is dict else None
    started=False
    try:
        fields={'format','registry','project_root','snapshot','version','registry_sha256','files_sha256','operation','request'}
        if (type(envelope) is not dict or not fields<=set(envelope) or
                set(envelope)-fields-{'diagnostic','health_report','background','host'} or
                type(envelope['format']) is not int or envelope['format']!=1):
            raise ValueError('Invalid private worker envelope.')
        # 7.7.0: the app this connection serves (absent: Cowork); its own projects and its own grant
        host=envelope.get('host','cowork')
        if host not in HOSTS or host=='cowork' and 'host' in envelope:
            raise ValueError('Invalid private worker envelope.')
        diagnostic=envelope.get('diagnostic',False)
        if (type(diagnostic) is not bool or diagnostic and
                (envelope['operation'] not in {'discover','health_status'} or 'health_report' in envelope)):
            raise ValueError('Only private read-only health probes are admitted.')
        background=envelope.get('background',False)
        if (type(background) is not bool or background and
                (diagnostic or 'health_report' in envelope or envelope['operation']!=BACKGROUND_OPERATION or
                 not valid_background_request(request))):
            raise ValueError('Only the private background run is admitted.')
        if 'health_report' in envelope:
            report=envelope['health_report']
            if (type(report) is not dict or set(report)!={'report','fingerprint_sha256'} or
                    type(report['report']) is not dict or
                    (report['fingerprint_sha256'] is not None and
                     (type(report['fingerprint_sha256']) is not str or len(report['fingerprint_sha256'])!=64)) or
                    len(canonical(report).encode())>16384):
                raise ValueError('Invalid private health observation.')
        if not background:validate_call(envelope['operation'],request)
        registry=RootRegistry(envelope['registry'],host=host)
        snapshot_path=safe_path(envelope['snapshot'])
        if snapshot_path.parent!=safe_path(registry.path.parent/'cowork-runtime') or not snapshot_path.name.startswith('engine-'):
            raise RootDenied('SNAPSHOT_LOCATION','The worker snapshot is outside its private runtime directory.')
        snapshot=Snapshot(safe_path(envelope['project_root']),snapshot_path,envelope['version'],
            envelope['registry_sha256'],envelope['files_sha256'],registry)
        current=snapshot.revalidate()
        # Read fresh from Setup's host-side registry on every call, never from the
        # request: revoking takes effect on the next call.
        grant=current.get('grant') if type(current) is dict else None
        if WINDOWS_WORKER:
            if not ISOLATED_WORKER:
                raise RootDenied('WORKER_CONTAINMENT_UNAVAILABLE','Windows containment requires the isolated worker entry point.')
            from project_memory_cowork_job import contain_current_process,JobUnavailable
            try:contain_current_process()
            except (JobUnavailable,OSError):
                raise RootDenied('WORKER_CONTAINMENT_UNAVAILABLE','The isolated Windows worker could not contain its child processes.')
        # This process serves one project and one call. Its module caches cannot
        # leak a different project's helper version into a later operation.
        plugin=str(Path(__file__).resolve().parent)
        sys.path[:]=[str(snapshot.scripts)]+[p for p in sys.path if p!=plugin]
        os.environ['MEMORY_DIRECT_IO']='1';os.environ['PYTHONDONTWRITEBYTECODE']='1'
        sys.dont_write_bytecode=True
        started=True
        with contextlib.redirect_stdout(Discard()),contextlib.redirect_stderr(Discard()):
            if background:return encode_result(run_background(snapshot,request),request)
            spec=importlib.util.spec_from_file_location('pm_cowork_project_engine',snapshot.scripts/'memory_db.py')
            module=importlib.util.module_from_spec(spec);sys.modules[spec.name]=module;spec.loader.exec_module(module)
            # Older approved API2 engines lack the additive recovery transport
            # interface. Never pass new private capabilities to that contract.
            capabilities=({'recovery_transport':'compact_mcp'}
                if (snapshot.scripts/'memory_v65_recovery_package.py').is_file() else {})
            finish=None;finalized=[False]
            if diagnostic:
                if not (snapshot.scripts/'memory_v65_response_accounting.py').is_file():
                    raise ValueError('The approved engine has no private diagnostic interface.')
                capabilities['recovery_internal']=True
            elif 'health_report' in envelope:
                finish,finalized=health_finalizer(envelope,snapshot)
                capabilities['recovery_response_finalize']=finish
            if grant is not None and not diagnostic and (snapshot.scripts/'memory_v651_standing_grant.py').is_file():
                # The person's standing grant for this project (Setup), bound by the
                # approved engine's own observer. Older engines never receive it.
                spec=importlib.util.spec_from_file_location('pm_cowork_standing_grant',snapshot.scripts/'memory_v651_standing_grant.py')
                grants=importlib.util.module_from_spec(spec);spec.loader.exec_module(grants)
                if host=='cowork':
                    capabilities['standing_grant']=dict(grant)
                    capabilities['current_request_observer']=grants.registration(grant)
                elif isinstance(getattr(grants,'OPENCLAW_MODE',None),str):
                    # 7.7.0: OpenClaw's own grant; an engine older than 7.7.0 has no OpenClaw grant, so saving stays off.
                    capabilities['standing_grant']=dict(grant)
                    capabilities['standing_grant_mode']=grants.OPENCLAW_MODE
                    capabilities['current_request_observer']=grants.registration(grant,grants.OPENCLAW_MODE)
            result=module.execute_v61(str(snapshot.root/'project_memory/memory.sqlite'),envelope['operation'],request,
                direct_io=True,allowed_roots=[str(snapshot.root)],
                adapter_capabilities=capabilities)
            if finish is not None and not finalized[0]:result=finish(result)
        return encode_result(result,request)
    except Exception as error:
        code=error.code if isinstance(error,RootDenied) else ('WORKER_FAILED' if started else 'REQUEST_INVALID')
        return canonical(failure(code,request,unknown=started)).encode()


def main():
    global ISOLATED_WORKER
    ISOLATED_WORKER=True
    raw=sys.stdin.buffer.read(MAX_REQUEST_BYTES+1)
    if len(raw)>MAX_REQUEST_BYTES:
        result=canonical(failure('REQUEST_TOO_LARGE')).encode()
    else:
        try:envelope=parse(raw)
        except Exception:envelope=None
        result=execute(envelope)
    sys.stdout.buffer.write(result);sys.stdout.buffer.flush()
    return 0


if __name__=='__main__':raise SystemExit(main())
