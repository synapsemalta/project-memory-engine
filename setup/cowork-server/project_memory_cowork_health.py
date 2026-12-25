# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Bounded, read-only Cowork observations for a persistent dispatcher process.

Only previously completed client calls contribute to the report. Internal probes
run inside the caller's existing dispatch slot and never call Dispatcher.call.
They carry no native identity and cannot authorize a task or source mutation.
"""
from __future__ import annotations
import asyncio
import copy
import time
import uuid
from memory_v65_mcp_health import ServerHealth
from memory_v65_adapter_cowork import transport_profile

SESSION='cowork:unconfirmed'
MAX_ROOTS=256
# The connector has no hooks, so "automatic checkpointing unavailable" holds for
# every call. Show it once per project per half hour instead (6.5.8).
WARNING_REPEAT_SECONDS=1800
PROBE_TIMEOUT_SECONDS=3
REQUIRED=('memory_v65_health_control.py','memory_v65_response_accounting.py',
          'memory_v65_adapter_cowork.py','memory_v65_mcp_health.py')


class CoworkHealth:
    def __init__(self):
        self.health=ServerHealth()
        self.previous={}
        self.warned={}
        self.completed_calls=0
        self.startup_profile=self.connection_profile()

    def connection_profile(self):
        try:
            observed=transport_profile();components=observed['fingerprint']['components']
            integration=observed['integration']
            initial=getattr(self,'startup_profile',{}).get('current_fingerprint_sha256')
            current=observed['fingerprint']['sha256']
            return {'available':True,'current_fingerprint_sha256':current,
                'startup_fingerprint_sha256':initial or current,
                'changed_since_server_start':initial!=current if initial else None,
                'comparison_available':initial is not None,
                'installed_app_version':components['installed_app_version'],
                'installed_app_build':components['installed_app_build'],
                'adapter_version':components['adapter_version'],'plugin_version':components['plugin_version'],
                'sdk_version':components['transport_dependencies']['mcp'],
                'engine_version':None,'active_app_version':None,
                'integration_observation_complete':integration['integration_observation_complete'],
                'core_server_entries_present':integration.get('core_server_entries_present'),
                'hook_entries_present':integration['hook_entries_present'],
                'transport_code_complete':components['transport_code_complete'],
                'project_selected':False,'store_accessed':False,'native_host_qualified':False,
                'capability_state':'unverified',
                'scope':'Public profile at server start and status. New process resets comparison; exact project evidence is checked before its explicit root call.'}
        except Exception:
            return {'available':False,'reason':'connection_profile_unavailable',
                    'project_selected':False,'store_accessed':False,'native_host_qualified':False}

    async def snapshot(self,invoke,snapshot,request):
        if not all((snapshot.scripts/name).is_file() for name in REQUIRED):
            return {'available':False,'reason':'engine_health_interface_unavailable'}
        async def inspect():
            project,epoch=request.get('project_id'),request.get('store_epoch')
            if not project or not epoch:
                found=await invoke('discover',{'api_version':2,'request_id':str(uuid.uuid4()),
                                             'budget':{'max_bytes':65536}})
                meta=(found.get('data',{}).get('stores',{}).get('durable') or {})
                project,epoch=meta.get('pm_project_id'),meta.get('pm_store_epoch')
            if not project or not epoch:
                return {'available':False,'reason':'store_identity_unavailable'}
            result=await invoke('health_status',{'api_version':2,'request_id':str(uuid.uuid4()),
                'project_id':project,'store_epoch':epoch,'host_session_key':SESSION,'agent_id':'root',
                'observation_scope':'project','budget':{'max_bytes':65536}})
            if not result.get('ok'):
                return {'available':False,'reason':'health_read_failed'}
            return {**result['data'],'available':True}
        try:
            return await asyncio.wait_for(inspect(),PROBE_TIMEOUT_SECONDS)
        except asyncio.CancelledError:
            raise
        except Exception:
            return {'available':False,'reason':'health_read_unavailable'}

    async def begin(self,invoke,snapshot,request):
        key=(str(snapshot.root),SESSION)
        observed=await self.snapshot(invoke,snapshot,request)
        tracked=False
        try:
            if observed['available']:
                fingerprint=observed['fingerprint']['sha256']
                previous=self.previous.get(key)
                if previous and previous!=fingerprint:
                    observed=copy.deepcopy(observed)
                    observed['previous_fingerprints'].append({'fingerprint_sha256':previous})
                if key not in self.previous and len(self.previous)>=MAX_ROOTS:
                    del self.previous[next(iter(self.previous))]
                self.previous[key]=fingerprint
            report=self.health.report(key,observed,False)
            if observed['available']:
                tracked=self.health.monitor.begin(key,observed.get('hook_marker'))
        except Exception:
            observed={'available':False,'reason':'health_response_incomplete'}
            report=self.health.report(key,observed,False)
        report.update(observation_timing='before_current_call; counts cover previous completed calls',
            observation_scope='Cowork activity for this project; exact chat identity is unavailable',
            automatic_checkpointing=report.get('automatic_checkpointing','unverified'),
            identity_exact=False,continuous_monitoring=False,native_host_qualified=False)
        self.once(key,report)
        return {'key':key,'tracked':tracked,'report':report,
                'supports_finalize':all((snapshot.scripts/name).is_file() for name in REQUIRED),
                'fingerprint_sha256':(observed.get('fingerprint') or {}).get('sha256')}

    def once(self,key,report,now=None):
        """Mark a repeat of the same unavailable state so the warning is not added again."""
        if report.get('state')!='unavailable':
            self.warned.pop(key,None);return report
        now=time.monotonic() if now is None else now
        last=self.warned.get(key)
        if last is not None and now-last<WARNING_REPEAT_SECONDS:
            report['warning_already_shown']=True
        else:
            if key not in self.warned and len(self.warned)>=MAX_ROOTS:del self.warned[next(iter(self.warned))]
            self.warned[key]=now
        return report

    def complete(self,ticket):
        if ticket is None or ticket.get('completed'):return
        self.health.complete(ticket)
        ticket['completed']=True
        self.completed_calls+=1

    def status(self):
        return {'server_instance_id':self.health.instance_id,
                'completed_project_calls':self.completed_calls,
                'tracked_roots':len(self.previous),'maximum_tracked_roots':MAX_ROOTS,
                'continuous_monitoring':False,'exact_chat_identity':False,
                'connection_profile':self.connection_profile(),
                'scope':'This server process; project checks occur before client memory calls. Reconnect resets counters.'}
