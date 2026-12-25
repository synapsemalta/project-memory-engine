# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Shared delivery boundary for guarded API2 reads during an open recovery.

The outer delivery lock is distinct from core owner/task locks. An independent
child runs the unchanged typed operation with a reduced response budget. Trusted
per-call input capabilities are copied by reference, never reconstructed from JSON.
"""

from memory_v65_features import feature_enabled
import copy
import uuid

READS={'prepare_context','resume_task','search_memory','expand_records','memory_changes',
       'request_status','notice_status','task_binding_status','operation_status','jobs_status',
       'watch_status','health_status','consolidation_queue','consolidation_status','consolidation_prior','task_lease_status'}
METADATA_RESERVE=1024
ADAPTER_RESERVE=1024
CAPABILITIES=('recovery_input_attestor','action_evidence_registry','recovery_evidence_attestors',
              'request_acceptance_attestor','native_request_identity','current_request_observer','standing_grant',
              'standing_grant_mode')


def _route(foundation,watch_key):
    c,v,r=foundation.c,foundation.v,foundation.request
    requests=v.load_module('pm650_read_route_request','memory_v62_requests.py')
    recovery=v.load_module('pm650_read_route_recovery','memory_v62_recovery.py')
    route=copy.deepcopy(r)
    with c.connection(maintenance=True) as conn:
        meta=foundation._store_check(conn)
        if not route.get('task_run_id'):
            binding=v.load_module('pm650_read_route_binding','memory_v621_binding.py')
            try:task,_=binding.resolve(c,v,conn,meta,r,str(c.project_root))
            except v.PMError as error:
                if error.code=='IDENTITY_REQUIRED':
                    foundation.pm65_route_observation='identity_missing'
                    return None
                raise
            route['task_run_id']=task['task_run_id']
        else:
            probe=requests.RequestControl(foundation)
            task=probe._task(conn)
        route['context_generation']=task['context_generation']
    foundation.pm65_route_observation='bound'
    # This private view authenticates billing ownership. The original request,
    # including an obsolete caller generation, is still validated by the child.
    routed=type(foundation)(c,vars(v));routed.operation='request_status';routed.request=route
    control=recovery.control_class(requests)(routed)
    key=watch_key(control)
    with c.connection(plane='continuity',maintenance=True) as conn:
        c._assert_continuity(conn)
        if not v.table_exists(conn,'pm65_watch'):
            control.need('recovery_episode_id' not in r,'RECOVERY_REQUIRED','No recovery watch exists for this tag.')
            return None
        row=conn.execute('SELECT state_json FROM pm65_watch WHERE watch_key=?',(key,)).fetchone()
        if row is None:
            control.need('recovery_episode_id' not in r,'RECOVERY_REQUIRED','No exact recovery watch exists for this tag.')
            return None
        state=v.strict_loads(row[0])
        if 'recovery_episode_id' not in r and not state.get('recovery_due'):
            return None
        # Project/epoch/owner were authenticated above. Only an actual recovery
        # needs enforced-request/worktree validation. Legacy tasks without a
        # recovery must retain the pending IDs needed for first request capture.
        with c.connection(maintenance=True) as durable:control._read_task(durable)
        if 'recovery_episode_id' in r:
            control.need(r.get('context_generation')==route['context_generation'],
                         'REBASE_REQUIRED','Tagged recovery generation changed.')
            from memory_v65_recovery_tag import current,admission
            current(control)
            eid=r['recovery_episode_id']
            if not state.get('recovery_due'):
                admission(conn,control,key,eid,route['context_generation'])
                return control,key,eid
        elif not state.get('recovery_due'):return None
        from memory_v65_episode_store import recovery_episode
        episode=recovery_episode(conn,key,route['context_generation'])
        control.need(episode is not None,'EPISODE_RESET_PENDING','The current generation has no acknowledged recovery reset yet.')
        if 'recovery_episode_id' in r:
            control.need(r['recovery_episode_id']==episode['episode_id'],'RECOVERY_CLOSED','Recovery episode tag is not current.')
    return control,key,episode['episode_id']


def _child(foundation,operation,request,preview,projection,*,accounting_ended=False,delivery=None,optional_target=None):
    c=foundation.c
    child=type(c)(c.L,c.db,c.explicit_direct,clock=c.clock,fault_hook=c.fault_hook,
                  allowed_roots=c.allowed_roots,approval_attestor=c.approval_attestor)
    child.pm65_recovery_internal=True
    child.pm65_recovery_preview=preview
    child.pm65_recovery_project=projection
    child.pm65_recovery_accounting_ended=accounting_ended
    child.pm65_recovery_inspection_limit=1048576
    child.pm65_recovery_delivery=copy.deepcopy(delivery)
    child.pm65_recovery_optional_target=optional_target
    for name in CAPABILITIES:
        if hasattr(c,name):setattr(child,name,getattr(c,name))
    request=copy.deepcopy(request)
    request['deadline_ms']=min(request.get('deadline_ms',5000),max(1,int(c.remaining()*1000)))
    try:return child.execute(operation,request)
    finally:
        # The child retains the existing explicit human-wait suspension contract.
        # A legitimate wait extends its deadline; bookkeeping uses that same end.
        c.deadline=child.deadline


WAY_OUT=(' To continue: call recovery_end for this episode (everything already delivered is kept),'
         ' then prepare_context again; that complete preparation finishes recovery.')


def _refusal(foundation,rid,reason,*,episode_id=None):
    # An exhausted allowance must never leave the chat without a way forward:
    # name the explicit end, after which a normal-budget baseline completes recovery.
    error={'code':'RECOVERY_BUDGET_EXCEEDED','message':reason,
           'retry_action':'obtain_fresh_occupancy_or_continue_independent_work','details':{}}
    if episode_id is not None:
        error.update(message=reason+WAY_OUT,retry_action='recovery_end_then_prepare_context',
                     details={'next_operation':'recovery_end','episode_id':episode_id})
    result=foundation._base_response()
    result.update(ok=False,status='recovery_budget_exceeded',error=error)
    result['data'].update(recovery_id=rid,context_prepared=False,required_complete=False,
        mutation_ready=False,recovery_complete=False,external_action_authorized=False,
        recovery_accounting_incomplete=True)
    return result


# 7.7.0: known delivery failures as closed reason codes (memory_v65_response_accounting.DELIVERY_REASONS has their
# fixed texts). Matched on the engine's and the native connector's own fixed messages, never shown.
DELIVERY_FAILURES={'Mandatory response leaves no room for bounded native diagnostics.':'reply_exceeds_room_left',
                   'Complete response exceeded its reserved ceiling.':'reply_exceeds_reserved_room',
                   'Post-end completion exceeded its caller budget.':'reply_exceeds_room_left',
                   'A native reply can be finalized only once.':'reply_finalized_twice'}


def failed_outcome(foundation,error):
    """Preserve real child effects if later accounting/delivery fails."""
    previous=foundation.pm65_managed_outcome
    result={k:copy.deepcopy(previous.get(k)) for k in ('api_version','request_id','operation_id',
        'project_id','store_epoch','durable_committed','continuity_committed','commit_state')}
    if getattr(error,'commit_state',None)=='unknown':
        result['commit_state']='unknown';result['continuity_committed']=None
    details={'cause':getattr(error,'code',type(error).__name__)}
    reason=DELIVERY_FAILURES.get(str(error)) if not hasattr(error,'code') else None
    if reason:details['reason']=reason
    result.update(ok=False,status='recovery_delivery_failed',retry_safe=False,same_request_retry_safe=False,
        error={'code':'RECOVERY_DELIVERY_INCOMPLETE','message':'Read completed but recovery delivery/accounting failed. Inspect the exact context and ledger.',
               'details':details,'retry_action':'inspect_context_and_ledger'},warnings=[],
        data={'mutation_ready':False,'recovery_complete':False,'required_complete':False,
              'external_action_authorized':False,'recovery_accounting_incomplete':True})
    context=previous.get('data',{}).get('context_id')
    if context:result['data']['historical_context_id']=context
    return result


def _after_end(foundation,operation,control,key,rid,generation,completion,locked):
    """Normal budgets after explicit end; full validation still finishes recovery."""
    c,v,r=foundation.c,foundation.v,foundation.request
    requested=r.get('budget') or {};limit=min(requested.get('max_bytes',1048576),requested.get('max_tokens',1048576))
    finalize=getattr(c,'recovery_response_finalize',None)
    child_limit=limit-METADATA_RESERVE-(ADAPTER_RESERVE if finalize is not None else 0)
    if child_limit<2048:
        return _refusal(foundation,rid,'Caller budget cannot hold a complete baseline and completion metadata after explicit recovery end.')
    with locked(control):
        with c.connection(plane='continuity',maintenance=True) as conn:
            c._assert_continuity(conn)
            completion.check_episode(conn,key,rid,generation,allow_ended=True)
    request=copy.deepcopy(r);request['budget']={**requested,'max_bytes':child_limit}
    # Ending byte accounting does not deliver a newly prepared context. Keep
    # its authority pending until this exact preparation closes recovery.
    result=_child(foundation,operation,request,None,None,accounting_ended=True,
        delivery={'recovery_id':rid,'delivery_id':str(uuid.uuid4()),'watch_key':key,
                  'context_generation':generation,'accounting_ended':True})
    foundation.pm65_managed_outcome=copy.deepcopy(result)
    if finalize is not None:
        from memory_v65_response_accounting import native_finalize
        result=native_finalize(foundation,result,limit-METADATA_RESERVE)
    if not completion.candidate(operation,result):return result
    result['data']['recovery_completion']={'context_id':result['data']['context_id'],
        'recovery_id':rid,'accounting_state':'ended_before_preparation','post_recovery_anchor':'queued'}
    if len(v.canonical(result).encode())>limit:
        return failed_outcome(foundation,ValueError('Post-end completion exceeded its caller budget.'))
    c.fault('pm65_ended_prepare_ready',recovery_id=rid)
    with locked(control):
        proof=completion.validate(control,result)
        with c.connection(write=True,plane='continuity',maintenance=True,publish_unchanged=False) as conn:
            c._assert_continuity(conn);conn.pm_authorized=True
            completion.finish(conn,key,rid,generation,proof,now_ms=c.now(),allow_ended=True)
    c.fault('pm65_ended_prepare_finished',recovery_id=rid)
    return result


def maybe_execute(foundation,operation,control_factory):
    """Return None when no recovery applies; otherwise return a final API2 result."""
    c,v,r=foundation.c,foundation.v,foundation.request
    if operation not in READS or getattr(c,'pm65_recovery_internal',False):return None
    raw=c.L.read_config_block(str(c.directory),'continuity')
    if not feature_enabled(c, 'v65_recovery_enabled', raw):return None
    # Ordinary API2 callers can load the core by absolute path without adding
    # its directory to sys.path. Disabled recovery must not import its runtime.
    from memory_v65_recovery_budget import Allowance,payload_limit,overhead
    from memory_v65_recovery_store import account,open_recovery,reserve,resize_reserved,update_allowance,inspect
    from memory_v65_recovery_package import current_allowance
    from memory_v65_required_fit import admit,fit
    from memory_v65_recovery_projection import ContextProjection
    import memory_v65_recovery_finish as completion
    from memory_v65_lifecycle import locked
    from memory_v65_watch import watch_key
    from memory_v65_schema import ensure
    # Original validation is never weakened by silently correcting a bad budget.
    original=control_factory(foundation);original.validate()
    selected=_route(foundation,watch_key)
    if selected is None:return None
    control,key,eid=selected;generation=control.r['context_generation']
    # Route authentication observes the current task for billing, but must not
    # silently upgrade a stale caller. Refuse before opening/charging a ledger:
    # otherwise a budget error hides the generation needed after compaction.
    control.need('context_generation' not in r or r['context_generation']==generation,
                 'REBASE_REQUIRED','Recovery generation changed; inspect the exact task without an obsolete generation.')
    did=str(uuid.uuid4());finalize=getattr(c,'recovery_response_finalize',None);prepared_ref=None
    from memory_v65_recovery_tag import current as tagged_current,admission
    with control.f._guard(c.directory/'runtime/coordination'/('recovery-delivery-'+key)):
        with locked(control):
            with c.connection(maintenance=True) as conn:control._read_task(conn)
            if 'recovery_episode_id' in r:tagged_current(control)
            with c.connection(write=True,plane='continuity',maintenance=True,publish_unchanged=False) as conn:
                c._assert_continuity(conn);conn.pm_authorized=True;ensure(conn)
                state=v.strict_loads(conn.execute('SELECT state_json FROM pm65_watch WHERE watch_key=?',(key,)).fetchone()[0])
                current=current_allowance(control,state,eid,invocation=foundation)
                budget=open_recovery(conn,key,eid,generation,current,now_ms=c.now());rid=budget['recovery_id']
                if 'recovery_episode_id' in r:prepared_ref=admission(conn,control,key,eid,generation)
                standard=current
                possible,fit_offer=admit(control,current,operation,prepared=prepared_ref is not None,
                    previous=Allowance(**budget['allowance']))
                required_fit=None
                if prepared_ref is not None:
                    current=possible;required_fit=fit_offer
                if budget['state']=='open' or prepared_ref is not None:
                    budget=update_allowance(conn,key,rid,generation,current,
                        expected_revision=budget['allowance_revision'],now_ms=c.now(),prepared_ref=prepared_ref)
                available=payload_limit(Allowance(**budget['allowance']),budget['charged_bytes'],budget['reserved_bytes'])
                optional_available=payload_limit(standard,budget['charged_bytes'],budget['reserved_bytes'])
                possible_available=(available if prepared_ref is not None else
                    payload_limit(possible,budget['charged_bytes'],budget['reserved_bytes']))
                # 7.5.0: a complete baseline with no fresh reading of the
                # chat's size always has the must-have floor (32,768 bytes unless the watcher raised it). The
                # Claude Code desktop app runs no status line, so its allowance is a 3,000-byte guess and the
                # card alone used half of it: every first recovery read was refused. Only this delivery may
                # overdraw, labelled in the ledger; optional results keep the ordinary allowance.
                floor=None
                if (operation=='prepare_context' and prepared_ref is None and 'recovery_episode_id' not in r
                        and budget['state']=='open' and Allowance(**budget['allowance']).basis!='fresh_occupancy'):
                    from memory_v75_watch_limits import must_have_floor
                    floor=must_have_floor(c.project_root)
                    room=max(0,floor-budget['charged_bytes']-budget['reserved_bytes']-overhead('tool',Allowance(**budget['allowance'])))
                    if room>possible_available:possible_available=room
                    else:floor=None
        if budget['state']=='ended' and 'recovery_episode_id' not in r and operation in {'prepare_context','memory_changes'}:
            return _after_end(foundation,operation,control,key,rid,generation,completion,locked)
        if 'recovery_episode_id' in r:
            with locked(control):
                tagged_current(control)
                with c.connection(plane='continuity',maintenance=True) as conn:
                    prepared_ref=admission(conn,control,key,eid,generation)
        if budget['state']!='open' and prepared_ref is None:return None
        if getattr(c,'recovery_transport','canonical')=='unqualified_mcp':
            return _refusal(foundation,rid,'This host response format is not qualified for bounded recovery; no memory content returned.')
        requested=r.get('budget') or {}
        # 6.6.0: pure status reads get a small fixed ceiling while recovery is open,
        # so they cannot spend the allowance meant for recovered memory.
        from memory_v65_response_accounting import STATUS_READS,STATUS_CAP_MESSAGE
        status_cap=None
        if operation in STATUS_READS:
            from memory_v65_config import parse
            status_cap=parse(raw,keys=('status_read_max_bytes_during_recovery',))[0]['status_read_max_bytes_during_recovery']
        ceiling=min(requested.get('max_bytes',1048576),requested.get('max_tokens',1048576),status_cap or 1048576)
        final_limit=min(available,ceiling)
        normal_limit=final_limit
        possible_limit=min(possible_available,ceiling)
        child_limit=possible_limit-METADATA_RESERVE-(ADAPTER_RESERVE if finalize is not None else 0)
        if child_limit<2048:
            if operation=='request_status' and 'recovery_episode_id' not in r:
                from memory_v65_pending_control import snapshot
                pending=snapshot(original,eid)
                if pending is not None:
                    # Preserve only authenticated control metadata. Final delivery
                    # uses the existing 2048-byte diagnostic path and same ledger.
                    foundation.pm65_pending_control=copy.deepcopy(pending)
                    result=_refusal(foundation,rid,'Current input needs capture before recovery can continue.')
                    result['error']['code']='REQUEST_CAPTURE_PENDING'
                    result['data']['pending_input']=pending
                    return result
            # No child/context registration occurs. A complete refusal may itself
            # be too large at zero remaining bytes; keep that limitation explicit.
            return _refusal(foundation,rid,'Remaining allowance cannot hold the complete read and its framing. No memory content returned.',
                            episode_id=eid if 'recovery_episode_id' not in r else None)
        estimate=[None];floor_used=[False]
        def preview(actual_control,response_upper_bound):
            nonlocal budget,final_limit,required_fit
            upper=response_upper_bound+METADATA_RESERVE+(ADAPTER_RESERVE if finalize is not None else 0)
            # Context preflight can already own the child's owner lock. Reuse its
            # authenticated control/connection; never nest another owner guard.
            child=actual_control.c
            with child.connection(write=True,plane='continuity',maintenance=True,publish_unchanged=False) as conn:
                child._assert_continuity(conn);conn.pm_authorized=True
                if upper>normal_limit and floor is not None:
                    # 7.5.0: the must-have floor (above), never past it; its way out stays the explicit end.
                    actual_control.need(getattr(child,'pm65_required_baseline_preflight',False) is True,
                        'CONTEXT_INCOMPLETE','This read exceeds its ordinary recovery allowance.')
                    latest=inspect(conn,key,rid,generation)
                    framing=overhead('tool',Allowance(**latest['allowance']))
                    held=0 if estimate[0] is None else estimate[0]+framing
                    room=max(0,floor-latest['charged_bytes']-(latest['reserved_bytes']-held)-framing)
                    if upper>min(possible_limit,room):
                        _note(foundation,'must_have_floor_exceeded',needed_bytes=upper,floor_bytes=floor,
                              standard_max_bytes=latest['allowance']['max_bytes'])
                        actual_control.f.fail('RECOVERY_BUDGET_EXCEEDED',
                            'This complete baseline needs more than the must-have floor.'+WAY_OUT,
                            next_operation='recovery_end',episode_id=eid)
                    final_limit=min(possible_limit,room);floor_used[0]=True
                elif upper>normal_limit:
                    # Only the complete baseline's private preflight can admit
                    # extra room. Ordinary memory_changes output cannot do so.
                    actual_control.need(prepared_ref is None and fit_offer is not None and
                        getattr(child,'pm65_required_baseline_preflight',False) is True,
                        'CONTEXT_INCOMPLETE','This read exceeds its ordinary recovery allowance.')
                    latest=inspect(conn,key,rid,generation)
                    observed_state=v.strict_loads(conn.execute('SELECT state_json FROM pm65_watch WHERE watch_key=?',(key,)).fetchone()[0])
                    observed=current_allowance(control,observed_state,eid,invocation=foundation)
                    maximum,offer=admit(control,observed,operation)
                    actual_control.need(offer is not None,'RECOVERY_BUDGET_EXCEEDED',
                        'Fresh occupancy no longer admits a larger complete baseline.'+WAY_OUT)
                    framing=overhead('tool',maximum)
                    held=0 if estimate[0] is None else estimate[0]+framing
                    aggregate=latest['charged_bytes']+latest['reserved_bytes']-held+upper+framing
                    admitted=fit(observed,aggregate)
                    budget=update_allowance(conn,key,rid,generation,admitted,
                        expected_revision=latest['allowance_revision'],now_ms=child.now())
                    final_limit=min(possible_limit,payload_limit(Allowance(**budget['allowance']),
                        budget['charged_bytes'],budget['reserved_bytes']-held))
                    required_fit={**offer,'admitted_bytes':budget['allowance']['max_bytes'],
                        'required_preflight_bytes':response_upper_bound}
                actual_control.need(upper<=final_limit,'CONTEXT_INCOMPLETE',
                    'Complete response exceeds its caller or recovery ceiling.')
                over=floor if floor_used[0] else None
                if estimate[0] is None:
                    reserve(conn,key,rid,generation,did,operation,kind='tool',payload_bytes=upper,now_ms=child.now(),prepared_ref=prepared_ref,
                            overdraw_ceiling=over)
                elif estimate[0]!=upper:
                    resize_reserved(conn,key,rid,generation,did,expected_limit=estimate[0],payload_bytes=upper,now_ms=child.now(),prepared_ref=prepared_ref,
                                    overdraw_ceiling=over)
            estimate[0]=upper
            child.fault('pm65_read_preflight_reserved',operation=operation,delivery_id=did)
        request=copy.deepcopy(r);request['budget']={**requested,'max_bytes':child_limit}
        projection=ContextProjection(key,rid,generation,prepared_ref=prepared_ref)
        result=_child(foundation,operation,request,preview,projection,
            delivery={'recovery_id':rid,'delivery_id':did,'watch_key':key,'context_generation':generation},
            optional_target=max(0,optional_available-METADATA_RESERVE-(ADAPTER_RESERVE if finalize is not None else 0)))
        if status_cap is not None and not result.get('ok') and (result.get('error') or {}).get('code')=='CONTEXT_INCOMPLETE':
            # Name the cap and the way forward instead of a generic size refusal.
            result['error'].update(code='RECOVERY_BUDGET_EXCEEDED',message=STATUS_CAP_MESSAGE.format(status_cap),
                                   retry_action='finish_recovery_then_read_status',details={})
        if (floor is not None and estimate[0] is None and not result.get('ok')
                and (result.get('error') or {}).get('code')=='CONTEXT_INCOMPLETE'):
            # 7.5.0: the must-haves outgrew even the must-have floor before any reservation: name the explicit way out.
            needed=((result.get('error') or {}).get('details') or {}).get('minimum_required_bytes')
            _note(foundation,'must_have_floor_exceeded',needed_bytes=needed,floor_bytes=floor,
                  standard_max_bytes=budget['allowance']['max_bytes'])
            return _refusal(foundation,rid,'This complete baseline needs more than the must-have floor.',episode_id=eid)
        if (not result.get('ok') and estimate[0] is None and
                len(v.canonical(result).encode())+(ADAPTER_RESERVE if finalize is not None else 0)>final_limit-METADATA_RESERVE):
            # 7.7.0: a refusal that reserved no room (prepare_context refused before sizing, for example while input
            # waits for capture) holds no memory content. It goes back to the final read boundary, which delivers it
            # as the bounded diagnostic with its own code, charged to this recovery (outside the allowance when that
            # is full). Before, it was sized against the ordinary allowance (about 3,000 bytes in a chat with no fresh
            # size reading, such as the Claude Code desktop app): the native finalizer found no room and the chat got
            # RECOVERY_DELIVERY_INCOMPLETE with only "cause: RuntimeError" after every compaction.
            return result
        foundation.pm65_managed_outcome=copy.deepcopy(result)
        if finalize is not None:
            from memory_v65_response_accounting import native_finalize
            result=native_finalize(foundation,result,final_limit-METADATA_RESERVE)
        completing=prepared_ref is None and completion.candidate(operation,result)
        result.setdefault('data',{})['recovery_budget']={
            'recovery_id':rid,'delivery_id':did,'max_bytes':budget['allowance']['max_bytes'],
            'charged_before_bytes':budget['charged_bytes'],'payload_limit':final_limit,'framing_bytes':overhead('tool',Allowance(**budget['allowance'])),
            'basis':budget['allowance']['basis'],'accounting_scope':'guarded_recovery_reads_development',
            'all_recovery_reads_accounted':False,'recovery_open':budget['state']=='open' and not completing,
            'episode_id':eid,'explicit_episode_accounting':prepared_ref is not None}
        if required_fit is not None:result['data']['recovery_budget']['required_fit']=required_fit
        if floor is not None:
            # 7.5.0: the room a complete baseline has with no fresh reading of the chat's size (used: it needed it).
            result['data']['recovery_budget']['must_have_floor']={'floor_bytes':floor,'used':floor_used[0],
                'standard_max_bytes':budget['allowance']['max_bytes']}
        if completing:
            result['data']['recovery_completion']={'context_id':result['data']['context_id'],
                'recovery_id':rid,'episode_id':eid,'post_recovery_anchor':'queued'}
        # Preserve unknown durable outcomes; accounting never upgrades them to a
        # source success. The final successful ledger write is a continuity effect.
        if result.get('commit_state')!='unknown':result['commit_state']='committed'
        result['continuity_committed']=True;result['retry_safe']=False
        serialized=v.canonical(result)
        if len(serialized.encode())>final_limit:
            # Existing context builders preflight against child_limit. Keep any
            # unexpected oversize explicit, including a historical context ID.
            return failed_outcome(foundation,ValueError('Complete response exceeded its reserved ceiling.'))
        with locked(control):
            with c.connection(maintenance=True) as conn:control._read_task(conn)
            if 'recovery_episode_id' in r:tagged_current(control)
            if completing:completion.validate(control,result)
            with c.connection(write=True,plane='continuity',maintenance=True,publish_unchanged=False) as conn:
                c._assert_continuity(conn);conn.pm_authorized=True
                if completing:completion.check_episode(conn,key,rid,generation)
                over=floor if floor_used[0] else None
                if estimate[0] is None:
                    reserve(conn,key,rid,generation,did,operation,kind='tool',payload_bytes=len(serialized.encode()),now_ms=c.now(),prepared_ref=prepared_ref,
                            overdraw_ceiling=over)
                elif len(serialized.encode())>estimate[0]:
                    resize_reserved(conn,key,rid,generation,did,expected_limit=estimate[0],payload_bytes=len(serialized.encode()),now_ms=c.now(),prepared_ref=prepared_ref,
                                    overdraw_ceiling=over)
        c.fault('pm65_read_response_reserved',operation=operation,delivery_id=did)
        with locked(control):
            with c.connection(maintenance=True) as conn:control._read_task(conn)
            if 'recovery_episode_id' in r:tagged_current(control)
            proof=completion.validate(control,result) if completing else None
            with c.connection(write=True,plane='continuity',maintenance=True,publish_unchanged=False) as conn:
                c._assert_continuity(conn);conn.pm_authorized=True
                account(conn,key,rid,generation,did,serialized,content_refs=projection.delivered(result),now_ms=c.now(),prepared_ref=prepared_ref,
                        overdraw_ceiling=floor if floor_used[0] else None)
                if completing:completion.finish(conn,key,rid,generation,proof,now_ms=c.now())
        c.fault('pm65_read_response_accounted',operation=operation,delivery_id=did)
        if floor_used[0]:
            _note(foundation,'must_have_floor_used',used_bytes=len(serialized.encode()),floor_bytes=floor,
                  standard_max_bytes=budget['allowance']['max_bytes'])
        foundation.pm65_accounted_sha256=v.digest(result)
        return result


def _note(foundation,kind,**numbers):
    """7.5.0: a size event for the watcher's facts (memory_v75_watch_facts). Best effort: never changes the read."""
    try:
        from memory_v75_watch_facts import note_size
        note_size(foundation.c,foundation.request,kind,**numbers)
    except Exception:  # noqa: BLE001
        pass
