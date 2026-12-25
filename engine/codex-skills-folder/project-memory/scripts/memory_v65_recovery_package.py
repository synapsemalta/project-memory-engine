# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Guarded, opt-in API2 recovery package; no mutation-context authority.

This slice accounts the complete canonical API2 package response. Other reads,
hook cards and final MCP framing must join the coordinator before S5 qualifies.
The package never returns a request manifest or mandatory authority records.
"""

from memory_v65_features import feature_enabled
import copy
import hashlib
import json
import uuid
from memory_v65_recovery_budget import Allowance,allowance,payload_limit,overhead
from memory_v65_recovery_store import (
    account,inspect,open_recovery,references,request_core_fallback,reserve,update_allowance)
from memory_v65_lifecycle import locked
from memory_v65_watch import watch_key
from memory_v65_schema import ensure

FIELDS={'task_run_id','context_generation','episode_id','budget','query','redeliver',
        'redeliver_reason','no_meter_core_once'}
CORE_FIELDS=('objective','current_subtask','exact_next_action','last_completed',
             'user_constraints','active_task_ids','relevant_decision_ids')


def observed_allowance(state,episode_id,now_ms,*,core=None):
    meter=state.get('recovery_meter') or {};sample=meter.get('sample') or {}
    available=meter.get('available') is True
    window=sample.get('window_tokens')
    capacity=window if available and type(window) is int and window>0 else None
    prior=state.get('context_capacity_tokens',state.get('effective_capacity_tokens'))   # 6.7.1: real room
    if capacity is not None and type(prior) is int and prior>0:capacity=min(capacity,prior)
    when=sample.get('timestamp_ms');used=sample.get('used_tokens')
    fresh=(meter.get('episode_id')==episode_id and meter.get('after_episode') is True and
        meter.get('fresh') is True and type(when) is int and -5000<=now_ms-when<=30000 and
        type(used) is int and used>=0)
    from memory_v65_config import recovery
    return allowance(capacity,used if fresh else None,occupancy_fresh=fresh,meter_available=available,
                     policy=recovery(core) if core is not None else None)


def current_allowance(control,state,episode_id,*,invocation=None):
    from memory_v65_recovery_meter import refresh
    observed=refresh(control,state,episode_id,invocation=invocation)
    return observed_allowance(observed,episode_id,control.c.now(),core=control.c)


def control_class(request_module,recovery_module):
    def factory(foundation):
        context_module=foundation.v.load_module('pm650_package_context','memory_v62_context.py')
        return _package_type(request_module,recovery_module,context_module)(foundation)
    return factory


def _package_type(request_module,recovery_module,context_module):
    Recovery=recovery_module.control_class(request_module)
    # Reuse the existing scoped knowledge reader and provider boundary; no new
    # search path can bypass required-source or exact-version checks.
    Context=context_module.control_class(request_module,recovery_module)

    class PackageControl(Context):
        def validate(self):
            if 'budget' not in self.r:self.r['budget']={'max_bytes':49152}
            Recovery.validate(self)
            self._text(self.r.get('episode_id'),'episode_id',100)
            self._text(self.r.get('query',''),'query',8000,empty=True)
            for key in ('redeliver','no_meter_core_once'):
                self.need(type(self.r.get(key,False)) is bool,'VALIDATION_ERROR','Expected a boolean '+key+'.')
            if self.r.get('redeliver'):
                self._text(self.r.get('redeliver_reason'),'redeliver_reason',300)
            else:self.need('redeliver_reason' not in self.r,'VALIDATION_ERROR','Redelivery reason requires redeliver=true.')
            raw=self.c.L.read_config_block(str(self.c.directory),'continuity')
            self.need(feature_enabled(self.c, 'v65_recovery_enabled', raw),
                      'RECOVERY_DISABLED','The development recovery package is not enabled in this project.')

        def decorate(self,response,error=None):
            if error is not None:
                # A stale/failed inspection must never leak its partial package.
                response['data'].pop('package',None)
                response['data']['recovery_accounting_incomplete']=True
            response['data'].update(context_prepared=False,required_complete=False,mutation_ready=False,
                current_input_confirmed=False,recovery_complete=False,external_action_authorized=False,
                provisional=True,native_host_qualified=False)
            return response

        def _ref_field(self,checkpoint,field,value):
            return {'kind':'checkpoint_field','checkpoint_id':checkpoint['checkpoint_id'],'field':field,
                    'sha256':hashlib.sha256(self.v.canonical(value).encode()).hexdigest()}

        def _data(self,snapshot,known):
            cp=snapshot.get('checkpoint') or {};selected=snapshot.get('selected_request')
            header={'project_id':self.r['project_id'],'store_epoch':self.r['store_epoch'],
                'task_run_id':self.r['task_run_id'],'context_generation':self.r['context_generation'],
                'episode_id':self.r['episode_id'],'active_request_ref':selected['ref'] if selected else None,
                'checkpoint_id':cp.get('checkpoint_id'),'checkpoint_sha256':cp.get('payload_sha256'),
                'checkpoint_reason':cp.get('reason'),'provisional':True}
            core={};refs=[]
            if cp.get('support_eligible') and cp.get('details_returned'):
                details=cp['working_details']
                self.need(all(k in details for k in CORE_FIELDS),'REQUEST_RECOVERY_INCOMPLETE','Checkpoint core is incomplete.')
                for field in CORE_FIELDS:
                    ref=self._ref_field(cp,field,details[field]);prior=known.get(self.v.digest(ref))
                    if prior and not self.r.get('redeliver'):
                        core[field]={'delivered_in':prior['delivered_in'],'reference':ref}
                        if prior['delivery_kind']=='card':core[field]['in_card']=True
                    else:core[field]=copy.deepcopy(details[field]);refs.append(ref)
            return {'package':{'header':header,'core':core,'permanent':[],'omitted_records':[],
                        'package_complete':True,'request_manifest_included':False,
                        'next':'Reconcile provisional progress with current instructions, then prepare a complete context.'}},refs

        def _optional(self,snapshot):
            if not self.r.get('query'):return []
            self._configuration(initial=True);self.r['max_records']=6;self._prepare_query()
            with self.c.connection(maintenance=True) as conn:
                _,_,scope=self._read_task(conn);knowledge=self._knowledge(conn,scope)
                items=[]
                for item in knowledge['relevant']:
                    _,payload=self.c._head(conn,item['kind'],item['id'],item['version'])
                    if payload is None:continue
                    text=payload['content'].get('summary')
                    if not isinstance(text,str):text=self.v.canonical(item['content'])
                    ref={'kind':'record','record_kind':item['kind'],'id':item['id'],'version':item['version'],
                         'sha256':self.v.digest(payload)}
                    items.append({'reference':ref,'summary':text,'authority':item['authority'],'status':item['status']})
            return items

        def _inspection(self):
            # Authentication may inspect complete stored request/source proofs.
            # They never leave this package API; its much smaller caller/ledger
            # limit applies to the final core, summaries and references below.
            # Keep the existing bounded 1 MiB inspection ceiling and all guards.
            output_limit=self.limit
            try:
                self.limit=1048576
                return self._snapshot()
            finally:self.limit=output_limit

        def invoke(self,response):
            self.validate();c,v,r=self.c,self.v,self.r;key=watch_key(self)
            if getattr(c,'pm65_hook_card',None) is not None:
                from memory_v65_recovery_card import invoke
                return invoke(self,response)
            did=str(uuid.uuid4());rid=None
            # A separate guard covers one delivery attempt; child/scoped readers
            # acquire normal owner/task locks themselves, without nested ownership.
            with self.f._guard(c.directory/'runtime/coordination'/('recovery-delivery-'+key)):
                with locked(self):
                    with c.connection(maintenance=True) as conn:self._read_task(conn)
                    with c.connection(plane='continuity',maintenance=True) as conn:
                        c._assert_continuity(conn)
                        self.need(v.table_exists(conn,'pm65_compaction_episodes'),'RECOVERY_REQUIRED','No observed compaction episode is available.')
                        row=conn.execute('SELECT state_json FROM pm65_watch WHERE watch_key=?',(key,)).fetchone()
                        self.need(row is not None,'RECOVERY_REQUIRED','Exact recovery watch is unavailable.')
                        state=v.strict_loads(row[0]);current=current_allowance(self,state,r['episode_id'])
                    with c.connection(write=True,plane='continuity',maintenance=True,publish_unchanged=False) as conn:
                        c._assert_continuity(conn);conn.pm_authorized=True;ensure(conn)
                        budget=open_recovery(conn,key,r['episode_id'],r['context_generation'],current,now_ms=c.now())
                        rid=budget['recovery_id']
                        self.need(budget['state']=='open','RECOVERY_REQUIRED','This recovery is already closed.')
                        # Fresh observations recompute the same allowance while
                        # preserving charges. An unchanged unavailable meter must
                        # not erase a previously granted one-time core fallback.
                        budget=update_allowance(conn,key,rid,r['context_generation'],current,
                            expected_revision=budget['allowance_revision'],now_ms=c.now())
                        # Uncertain earlier deliveries keep their reservations.
                        # A lost process does not establish what the host saw.
                        if r.get('no_meter_core_once'):
                            budget=request_core_fallback(conn,key,rid,r['context_generation'],now_ms=c.now())
                        else:budget=inspect(conn,key,rid,r['context_generation'])
                        limit=min(self.limit,payload_limit(Allowance(**budget['allowance']),budget['charged_bytes'],budget['reserved_bytes']))
                        self.need(limit>=512,'RECOVERY_BUDGET_EXCEEDED','No room remains for a complete recovery response; no memory content returned.')
                snapshot,signature=self._inspection()
                cp=snapshot.get('checkpoint') or {};wanted=[]
                if cp.get('support_eligible') and cp.get('details_returned'):
                    wanted=[self._ref_field(cp,k,cp['working_details'][k]) for k in CORE_FIELDS if k in cp['working_details']]
                with c.connection(plane='continuity',maintenance=True) as conn:
                    found=references(conn,key,rid,r['context_generation'],wanted)
                known={v.digest(x['reference']):x for x in found}
                data,refs=self._data(snapshot,known)
                headroom=None
                if self.r.get('query') and not budget['allowance']['core_only']:
                    from memory_v65_context_sizing import baseline_headroom
                    headroom=baseline_headroom(self,snapshot)
                data['recovery_budget']={'recovery_id':rid,'delivery_id':did,
                    'max_bytes':budget['allowance']['max_bytes'],'charged_before_bytes':budget['charged_bytes'],
                    'payload_limit':limit,'framing_bytes':overhead('tool',Allowance(**budget['allowance'])),'basis':budget['allowance']['basis'],
                    'accounting_scope':'canonical_API2_package_only_development','all_recovery_reads_accounted':False}
                if headroom is not None:
                    data['recovery_budget']['baseline_headroom']=headroom
                response['status']='recovery_package';response['data'].update(data)
                response=self.f._outcomes(response)
                # A successful return will include committed accounting. Include
                # those final outcome fields before sizing the exact reservation.
                response.update(commit_state='committed',continuity_committed=True,retry_safe=False)
                minimum=len(v.canonical(response).encode())
                if minimum>limit:
                    response['ok']=False;response['status']='recovery_budget_exceeded'
                    response['data'].pop('package')
                    response['error']={'code':'RECOVERY_BUDGET_EXCEEDED','message':'The mandatory package core does not fit; nothing was truncated.',
                        'details':{'minimum_required_bytes':minimum,'remaining_payload_bytes':limit,
                                   'checkpoint_id':cp.get('checkpoint_id'),'checkpoint_sha256':cp.get('payload_sha256')},
                        'retry_action':'obtain_fresh_meter_or_explicit_core_fallback'}
                    refs=[]
                elif not budget['allowance']['core_only']:
                    optional=self._optional(snapshot)
                    package=response['data']['package']
                    # Keep all omitted references before sizing any summaries.
                    # Summary growth may not spend the held baseline headroom.
                    package['omitted_records']=[item['reference'] for item in optional]
                    core_and_refs=len(v.canonical(response).encode())
                    optional_limit=max(core_and_refs,limit-headroom['bytes']) if headroom is not None else core_and_refs
                    for item in optional:
                        ref=item['reference'];prior=None
                        with c.connection(plane='continuity',maintenance=True) as conn:
                            seen=references(conn,key,rid,r['context_generation'],[ref])
                        if seen and not r.get('redeliver'):prior=seen[0]['delivered_in']
                        entry={'reference':ref,'delivered_in':prior} if prior else item
                        if len(item['summary'].encode())>600:
                            continue
                        index=package['omitted_records'].index(ref)
                        package['omitted_records'].pop(index)
                        package['permanent'].append(entry)
                        if len(v.canonical(response).encode())>optional_limit:
                            package['permanent'].pop();package['omitted_records'].insert(index,ref)
                        elif not prior:refs.append(ref)
                # Any concurrent input, scope or checkpoint change invalidates
                # the inspected package before its contents can leave the guard.
                c.fault('pm65_package_composed',recovery_id=rid,delivery_id=did)
                checked,latest=self._inspection()
                self.need(signature==latest and checked.get('checkpoint')==cp,'STALE_DURING_RECOVERY','Input or checkpoint changed while building the package.')
                if headroom is not None:
                    self.need(baseline_headroom(self,checked)==headroom,'STALE_DURING_RECOVERY',
                              'Required baseline changed while holding space for recovery.')
                serialized=v.canonical(response)
                self.need(len(serialized.encode())<=limit,'RECOVERY_BUDGET_EXCEEDED','Complete response including references does not fit; no partial reply is returned.')
                with locked(self):
                    with c.connection(maintenance=True) as conn:self._read_task(conn)
                    with c.connection(write=True,plane='continuity',maintenance=True,publish_unchanged=False) as conn:
                        c._assert_continuity(conn);conn.pm_authorized=True
                        reserve(conn,key,rid,r['context_generation'],did,'recovery_package',
                            kind='tool',payload_bytes=len(serialized.encode()),now_ms=c.now())
                c.fault('pm65_package_reserved',recovery_id=rid,delivery_id=did)
                with locked(self):
                    with c.connection(maintenance=True) as conn:self._read_task(conn)
                    with c.connection(write=True,plane='continuity',maintenance=True,publish_unchanged=False) as conn:
                        c._assert_continuity(conn);conn.pm_authorized=True
                        account(conn,key,rid,r['context_generation'],did,serialized,content_refs=refs,now_ms=c.now())
                c.fault('pm65_package_accounted',recovery_id=rid,delivery_id=did)
                self.f.pm65_accounted_sha256=v.digest(response)
                return response
    return PackageControl
