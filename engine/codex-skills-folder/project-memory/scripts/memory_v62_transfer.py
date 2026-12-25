# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Explicit two-party transfer of captured intent within one logical task/scope.

Transfer receipts authorize access to original provenance; they never rewrite
original owner, input-event identity, reservation or effect keys. Offers alone
provide no authority. All receiving work retains original-owner input barriers.
"""
from __future__ import annotations
import contextlib
import copy
import json
import uuid

FIELDS={'request_transfer':{'task_run_id','context_generation','active_request_ref','mode','confirmed',
    'target_task_run_id','target_context_generation','target_input_revision','offer_receipt_id','task_fence','budget'}}


def _key(v,run,rid):return 'pm62_transfer_'+v.digest([run,rid])

def _owner(v,task):return v.digest({'host_session_key':task['host_session_key'],'agent_id':task['agent_id']})


def chain(control,conn,run,rid,seen=None):
    """Authenticate bounded immutable offer/accept links, not an index assertion."""
    seen=set() if seen is None else seen
    key=_key(control.v,run,rid);value=control.v.metadata(conn).get(key)
    if value is None:return []
    control.need(key not in seen and len(seen)<16,'REQUEST_RECOVERY_INCOMPLETE','Transfer chain is cyclic or exceeds its bounded reader.');seen.add(key)
    receipt=control._one(conn,'SELECT * FROM pm_commits WHERE receipt_id=?',(value,))
    control.need(receipt is not None and receipt['operation_type']=='request_transfer' and receipt['task_run_id']==run
        and receipt['store_epoch']==control.r['store_epoch'],'REQUEST_RECOVERY_INCOMPLETE','Transfer receipt is missing or foreign.')
    result=control._json_owned(conn,receipt['result_json']);vm=control._json_owned(conn,receipt['validation_manifest_json'])
    link=result.get('transfer');control.need(type(link) is dict and vm.get('mode')=='accept' and result.get('mode')=='accept'
        and control._json_equal(link,vm.get('transfer')) and link.get('request_id')==rid and link.get('target_run')==run
        and link.get('target_owner')==receipt['owner_key'] and vm.get('project_id')==control.r['project_id'],
        'REQUEST_RECOVERY_INCOMPLETE','Accepted transfer identity differs.')
    offer=control._one(conn,'SELECT * FROM pm_commits WHERE receipt_id=?',(link.get('offer_receipt_id'),))
    control.need(offer is not None and offer['operation_type']=='request_transfer' and offer['store_epoch']==control.r['store_epoch']
        and offer['task_run_id']==link['source_run'] and offer['owner_key']==link['source_owner'],
        'REQUEST_RECOVERY_INCOMPLETE','Original transfer offer is missing or foreign.')
    offered=control._json_owned(conn,offer['result_json']);offerv=control._json_owned(conn,offer['validation_manifest_json'])
    control.need(offered.get('mode')=='offer' and offerv.get('mode')=='offer'
        and control._json_equal(offered.get('offer'),offerv.get('offer'))
        and all(control._json_equal(offered['offer'].get(k),link.get(k)) for k in ('source_run','source_owner','target_run','target_owner','request_id','source_ref')),
        'REQUEST_RECOVERY_INCOMPLETE','Transfer acceptance differs from its exact offer.')
    ref=result.get('active_request_ref',{});control.need(ref.get('id')==rid and type(ref.get('record_version')) is int
        and ref['record_version']==link['source_ref']['record_version']+1,'REQUEST_RECOVERY_INCOMPLETE','Transfer revision reference is invalid.')
    _,version=control.c._head_readonly(conn,'task',rid,ref['record_version'])
    control.need(version is not None and control._json_equal(version['provenance'].get('transfer_observation'),link)
        and version['provenance'].get('current_run')==run,'REQUEST_RECOVERY_INCOMPLETE','Transfer is not anchored to its immutable request revision.')
    earlier=chain(control,conn,link['source_run'],rid,seen)
    return earlier+[link]


def is_authorized_origin(control,conn,rid,owner,run):
    if owner==control.f._owner() and run==control.r['task_run_id']:return True
    return any((owner,run)==(x['source_owner'],x['source_run']) for x in chain(control,conn,control.r['task_run_id'],rid))


def binding_authorized(control,conn,binding):
    if binding['ingress_owner_key']==control.f._owner():return True
    return is_authorized_origin(control,conn,binding['active_request_id'],binding['ingress_owner_key'],binding['originating_run'])


def origins(control,conn):
    result={}
    for binding in conn.execute('SELECT * FROM pm_request_bindings WHERE task_run_id=? AND binding_state IN (?,?)',
                                (control.r['task_run_id'],'active','paused')):
        for item in chain(control,conn,control.r['task_run_id'],binding['active_request_id']):
            row=control._one(conn,'SELECT * FROM pm_task_runs WHERE task_run_id=?', (item['source_run'],))
            control.need(row is not None and _owner(control.v,row)==item['source_owner'],'REQUEST_RECOVERY_INCOMPLETE','Original transfer owner is unavailable.')
            result[row['task_run_id']]={k:row[k] for k in ('task_run_id','host_session_key','agent_id','input_revision')}
    return list(result.values())


def _control(foundation):
    module=foundation.v.load_module('pm62_transfer_request','memory_v62_requests.py')
    return module.RequestControl(foundation)


@contextlib.contextmanager
def owner_guard(foundation, *, planned=False, control=None):
    """Pre-read transfer chain, sorted owner guards, then exact chain recheck."""
    if foundation.operation=='request_notice':
        # Ingress persistence must survive a missing, locked or pre-migration DB.
        with foundation._guard(foundation.c.directory/'runtime/coordination'/('input-'+foundation._owner())):yield
        return
    control=_control(foundation) if control is None else control
    routing=None;owners={foundation._owner(),*getattr(foundation,'transfer_guard_owners',[])};before=[]
    if foundation.request.get('task_run_id'):
        with foundation.c.connection(maintenance=True) as conn:
            if 'pm_request_bindings' in {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}:
                before=origins(control,conn);owners.update(_owner(control.v,x) for x in before)
                row=conn.execute('SELECT task_run_id,task_id,worktree_id FROM pm_task_runs WHERE task_run_id=?',(foundation.request['task_run_id'],)).fetchone()
                routing=dict(row) if row is not None else None
    with contextlib.ExitStack() as stack:
        for owner in sorted(owners):stack.enter_context(foundation._guard(foundation.c.directory/'runtime/coordination'/('input-'+owner)))
        if not planned and foundation.request.get('task_run_id'):
            with foundation.c.connection(maintenance=True) as conn:
                control.need(control._json_equal(before,origins(control,conn)),'STALE_REQUEST','Transfer or original input changed while acquiring owner guards.')
        yield {'origins':before,'routing':routing} if planned else None


def check_plan(control,conn,targets):
    # Discovery chooses locks only. This fresh owned read remains authoritative.
    row=control._one(conn,'SELECT task_run_id,task_id,worktree_id FROM pm_task_runs WHERE task_run_id=?', (control.r['task_run_id'],))
    routing=dict(row) if row is not None else None
    control.need(control._json_equal(targets['routing'],routing) and control._json_equal(targets['origins'],origins(control,conn)),
        'STALE_REQUEST','Transfer, original input or task/worktree routing changed while acquiring guards.')


def pending_origins(control,conn):
    """Check original notices without binding them to the receiving owner."""
    pending=[]
    for origin in origins(control,conn):
        owner=_owner(control.v,origin)
        rows=control._acquired_rows(conn,"SELECT event_id FROM pm_input_events WHERE ingress_owner_key=? AND state IN ('pending','ambiguous') AND (task_run_id=? OR task_run_id IS NULL) LIMIT 65", (owner,origin['task_run_id']))
        control.need(len(rows)<=64,'REQUEST_RECOVERY_INCOMPLETE','Original input pending set exceeds bound.')
        pending.extend(r['event_id'] for r in rows)
        f=copy.copy(control.f);f.request={**control.r,'host_session_key':origin['host_session_key'],'agent_id':origin['agent_id'],'task_run_id':origin['task_run_id']}
        for path in f._pending_for_owner():
            _,body=f._lookup_notice(path.stem)
            if body['first_observation']['task_run_id'] not in (None,origin['task_run_id']):continue
            row=control._one(conn,'SELECT state,envelope_sha256 FROM pm_input_events WHERE event_id=?', (path.stem,))
            if row is None or row['state'] in {'pending','ambiguous'}:pending.append(path.stem)
            else:control.need(row['envelope_sha256']==control.v.digest(body),'REQUEST_RECOVERY_INCOMPLETE','Original input envelope differs.')
    return sorted(set(pending))



def worker_receipt_authorized(control,conn,receipt):
    """Allow only explicitly handed-off source follow-up, never sender-wide jobs."""
    if receipt is None or receipt['store_epoch']!=control.r['store_epoch']:return False
    if receipt['owner_key']==control.f._owner() and receipt['task_run_id']==control.r['task_run_id']:return True
    if receipt['operation_type'] not in {'commit_memory','promote_task_checkpoint'}:return False
    vm=control.v.strict_loads(receipt['validation_manifest_json']);ref=vm.get('active_request_ref',{})
    rid=ref.get('id')
    if not isinstance(rid,str) or not is_authorized_origin(control,conn,rid,receipt['owner_key'],receipt['task_run_id']):return False
    binding=control._one(conn,'SELECT * FROM pm_request_bindings WHERE task_run_id=? AND active_request_id=?', (control.r['task_run_id'],rid))
    if binding is None or binding['binding_state'] not in {'active','paused'}:return False
    _,payload=control.c._head_readonly(conn,'task',rid)
    if payload is None or payload['content']['request']['intent_revision']!=ref.get('intent_revision'):return False
    action=control._one(conn,'SELECT * FROM pm_request_actions WHERE active_request_id=? AND action_id=?', (rid,vm.get('action_id')))
    if action is None:return False
    control._dependency(conn,'pm62_transfer_actions','memory_v62_actions.py').authenticate_action(control,conn,dict(action),rid)
    return (vm.get('project_id')==control.r['project_id'] and vm.get('owner')==receipt['owner_key']
        and vm.get('source_integration') is True and vm.get('business_write_authorized') is True
        and action['operation_id']==receipt['operation_id'] and action['action_type']=='source_operation'
        and vm.get('request_binding',{}).get('reservation_sha256')==action['payload_sha256'])


def _direct_pending(control,conn):
    rows=control._acquired_rows(conn,"SELECT event_id FROM pm_input_events WHERE ingress_owner_key=? AND state IN ('pending','ambiguous') AND (task_run_id=? OR task_run_id IS NULL) LIMIT 65", (control.f._owner(),control.r['task_run_id']))
    control.need(len(rows)<=64,'REQUEST_RECOVERY_INCOMPLETE','Pending input exceeds bounded delivery inspection.')
    ids=[r['event_id'] for r in rows]
    for path in control.f._pending_for_owner():
        _,body=control.f._lookup_notice(path.stem)
        if body['first_observation']['task_run_id'] not in (None,control.r['task_run_id']):continue
        row=control._one(conn,'SELECT state,envelope_sha256 FROM pm_input_events WHERE event_id=?', (path.stem,))
        if row is None or row['state'] in {'pending','ambiguous'}:ids.append(path.stem)
        else:control.need(row['envelope_sha256']==control.v.digest(body),'REQUEST_RECOVERY_INCOMPLETE','Input envelope differs from stored event.')
    return ids


@contextlib.contextmanager
def delivery_guard(foundation,payload):
    """Sequential durable read under all ingress guards for a queued delivery."""
    f=copy.copy(foundation)
    f.request={**foundation.request,**{k:payload[k] for k in ('task_run_id','host_session_key','agent_id')},
        'store_epoch':payload.get('store_epoch',foundation.request['store_epoch']),'context_generation':payload['context_generation']}
    with owner_guard(f):
        with f.c.connection(maintenance=True) as conn:
            control=_control(f)
            control.need(not _direct_pending(control,conn) and not pending_origins(control,conn),'REQUEST_CAPTURE_PENDING',
                'Original transferred owner has newer unresolved input; delivery cannot advance current state.')
        yield


def historical_binding(control,conn,binding,payload):
    """A transferred-away binding is readable history, never current intent."""
    if payload['provenance'].get('current_run')==control.r['task_run_id']:return None
    control.need(binding['binding_state']=='history' and binding['selected']==0,
        'REQUEST_RECOVERY_INCOMPLETE','Transferred-away binding claims current authority.')
    links=chain(control,conn,payload['provenance']['current_run'],payload['id'])
    matches=[x for x in links if x['source_run']==control.r['task_run_id'] and x['source_owner']==control.f._owner()]
    control.need(len(matches)==1,'REQUEST_RECOVERY_INCOMPLETE','Transferred history has no exact authorized handoff.')
    link=matches[0];_,old=control.c._head_readonly(conn,'task',payload['id'],link['source_ref']['record_version'])
    control.need(old is not None,'REQUEST_RECOVERY_INCOMPLETE','Transferred history source revision is missing.')
    return {'ref':copy.deepcopy(link['source_ref']),'selected':False,'lifecycle':'transferred',
        'request':copy.deepcopy(old['content']['request']),'actions':[],'historical_only':True,
        'transferred_to_task_run_id':link['target_run'],'payload_sha256':control.v.digest(old)}

def control_class(request_module,recovery_module):
    Base=recovery_module.control_class(request_module)
    class TransferControl(Base):
        def remaining(self):
            self.c.deadline=min(self.c.deadline,self.original_deadline)
            return self.c.remaining()
        def validate(self):
            super().validate();self.v.uuid_field(self.r.get('operation_id'),'operation_id')
            self.need(self.r.get('confirmed') is True,'VALIDATION_ERROR','Explicit transfer confirmation required.')
            self.need(self.r.get('mode') in {'offer','accept'},'VALIDATION_ERROR','Transfer mode must be offer or accept.')
            checkpoint=self.v.load_module('pm62_transfer_checkpoint','memory_v62_checkpoint.py');checkpoint._ref(self,self.r.get('active_request_ref'))
            if self.r['mode']=='offer':
                self.f._privacy_identifier(self.r.get('target_task_run_id'),'target_task_run_id')
                self._int(self.r.get('target_context_generation'),'target_context_generation');self._int(self.r.get('target_input_revision'),'target_input_revision')
            else:self.f._privacy_identifier(self.r.get('offer_receipt_id'),'offer_receipt_id')
        def _compatible(self,source,target):
            self.need(source['task_run_id']!=target['task_run_id'] and source['task_id']==target['task_id']
                and source['worktree_id']==target['worktree_id'] and source['scope_sha256']==target['scope_sha256']
                and self._json_equal(self.v.strict_loads(source['scope_json']),self.v.strict_loads(target['scope_json']))
                and source['status']=='active' and target['status']=='active',
                'SCOPE_MISMATCH','Transfer requires distinct open runs of the same logical task and exact registered worktree scope.')
        def _offer_data(self,conn):
            source=self._task(conn,mutable=True);binding,payload=self._target(conn,self._bindings(conn),source)
            self.need(binding['selected'] and binding['binding_state']=='active' and payload['content']['request']['lifecycle']=='active',
                'STALE_REQUEST','Only selected active intent can be offered for transfer.')
            self.need(payload['provenance']['current_run']==source['task_run_id'],'OWNER_MISMATCH','Transferred-away intent cannot be offered by its historical owner.')
            target=conn.execute('SELECT * FROM pm_task_runs WHERE task_run_id=?',(self.r['target_task_run_id'],)).fetchone()
            self.need(target is not None,'REQUEST_BINDING_REQUIRED','Explicit receiving task run is unavailable.');target=dict(target);self._compatible(source,target)
            self.need(target['context_generation']==self.r['target_context_generation'] and target['input_revision']==self.r['target_input_revision'],
                'STALE_REQUEST','Target input/generation changed.')
            return source,target,binding,payload
        def _read_offer(self,conn):
            row=conn.execute('SELECT * FROM pm_commits WHERE receipt_id=?',(self.r['offer_receipt_id'],)).fetchone()
            self.need(row is not None and row['operation_type']=='request_transfer' and row['store_epoch']==self.r['store_epoch'],
                'REQUEST_BINDING_REQUIRED','Transfer offer is unavailable.')
            result=self.v.strict_loads(row['result_json']);vm=self.v.strict_loads(row['validation_manifest_json']);offer=result.get('offer')
            self.need(result.get('mode')=='offer' and self._json_equal(offer,vm.get('offer')) and vm.get('mode')=='offer'
                and offer.get('target_run')==self.r['task_run_id'] and offer.get('target_owner')==self.f._owner()
                and row['owner_key']==offer.get('source_owner') and row['task_run_id']==offer.get('source_run')
                and vm.get('owner')==row['owner_key'] and vm.get('project_id')==self.r['project_id'],
                'OWNER_MISMATCH','Offer is not addressed to the actual receiving run/owner.')
            return dict(row),offer
        def _confirm(self,offer,payload,phase,nonce):
            self.remaining()
            reg=getattr(self.c,'recovery_input_attestor',None)
            self.need(type(reg) is dict and set(reg)=={'adapter_id','source_sha256','coverage','attest'} and callable(reg['attest'])
                and reg['coverage']=='portable_explicit','REQUEST_RECOVERY_INCOMPLETE','Receiving owner must independently confirm current input and offered intent.')
            self._text(reg['source_sha256'],'source_sha256',64)
            import re
            self.need(re.fullmatch('[0-9a-f]{64}',reg['source_sha256']) is not None,'REQUEST_RECOVERY_INCOMPLETE','Confirmation source digest is invalid.')
            challenge={'format':1,'purpose':'accept_request_transfer','phase':phase,'invocation_nonce':nonce,
                'project_id':self.r['project_id'],'store_epoch':self.r['store_epoch'],'task_run_id':self.r['task_run_id'],
                'host_session_key':self.r['host_session_key'],'agent_id':self.r['agent_id'],'offer':copy.deepcopy(offer),
                'saved_request':copy.deepcopy(payload['content']['request']),'remaining_ms':max(1,int(self.remaining()*1000))}
            try:result=reg['attest'](copy.deepcopy(challenge))
            finally:self.remaining()
            self.need(type(result) is dict and set(result)=={'challenge_sha256','current_input_confirmed','coverage_revision'}
                and result['current_input_confirmed'] is True and result['challenge_sha256']==self.v.digest(challenge),
                'REQUEST_RECOVERY_INCOMPLETE','Fresh target input confirmation did not bind exact offered intent.')
            self._text(result['coverage_revision'],'coverage_revision',200)
            proof={'adapter_id':reg['adapter_id'],'source_sha256':reg['source_sha256'],'coverage_revision':result['coverage_revision']}
            if phase=='initial':self.confirmation_registration=(reg,reg['attest'],copy.deepcopy(proof))
            else:self.need(reg is self.confirmation_registration[0] and reg['attest'] is self.confirmation_registration[1]
                and self._json_equal(proof,self.confirmation_registration[2]),'REQUEST_RECOVERY_INCOMPLETE','Target confirmation changed during transfer.')
            return proof
        def invoke(self,response):
            self.original_deadline=self.c.deadline
            self.validate()
            with self.c.connection(maintenance=True) as conn:
                self._task(conn)
                if self._replay(conn):return response
                if self.r['mode']=='offer':source,target,binding,payload=self._offer_data(conn);offer=None
                else:
                    original,offer=self._read_offer(conn);source=dict(conn.execute('SELECT * FROM pm_task_runs WHERE task_run_id=?',(offer['source_run'],)).fetchone());target=self._task(conn)
                    _,payload=self.c._head(conn,'task',offer['request_id']);self._compatible(source,target)
            self.f.transfer_guard_owners=[_owner(self.v,source),_owner(self.v,target)]
            if offer:
                nonce=str(uuid.uuid4());self._confirm(offer,payload,'initial',nonce);confirmation=self._confirm(offer,payload,'final',nonce)
            with self.f._owner_guard():
                self._inspect_notices()
                with self.c._coordinate(task_id=source['task_id'],worktree_id=source['worktree_id']):
                    try:
                        with self.c.connection(write=True,semantic=True,maintenance=True,publish_unchanged=False) as conn:
                            self._task(conn,mutable=True)
                            if self._replay(conn):return response
                            if self.r['mode']=='offer':
                                source,target,binding,payload=self._offer_data(conn)
                                offer={'source_run':source['task_run_id'],'source_owner':_owner(self.v,source),'target_run':target['task_run_id'],
                                    'target_owner':_owner(self.v,target),'request_id':payload['id'],'source_ref':copy.deepcopy(self.r['active_request_ref']),
                                    'source_context_generation':source['context_generation'],'target_context_generation':target['context_generation'],
                                    'source_input_revision':source['input_revision'],'target_input_revision':target['input_revision'],
                                    'payload_sha256':self.v.digest(payload)}
                                result={'mode':'offer','offer':offer,'changed_requests':[],'mutation_ready':False,'transfer_authority_granted':False}
                                validation={'project_id':self.r['project_id'],'owner':self.f._owner(),'mode':'offer','offer':offer}
                            else:
                                registration=getattr(self.c,'recovery_input_attestor',None)
                                self.need(registration is self.confirmation_registration[0] and registration['attest'] is self.confirmation_registration[1]
                                    and all(registration.get(k)==confirmation[k] for k in ('adapter_id','source_sha256')),'REQUEST_RECOVERY_INCOMPLETE','Target confirmation capability changed before acceptance.')
                                target_pending,_=self._pending(conn,self._task(conn));self.need(not target_pending,'REQUEST_CAPTURE_PENDING','Receiving owner has newer unresolved input.')
                                original,fresh_offer=self._read_offer(conn);self.need(self._json_equal(offer,fresh_offer),'STALE_REQUEST','Offer changed during target confirmation.')
                                source=dict(conn.execute('SELECT * FROM pm_task_runs WHERE task_run_id=?',(offer['source_run'],)).fetchone());target=self._task(conn,mutable=True);self._compatible(source,target)
                                binding=dict(conn.execute('SELECT * FROM pm_request_bindings WHERE task_run_id=? AND active_request_id=?',(source['task_run_id'],offer['request_id'])).fetchone())
                                _,payload=self.c._head(conn,'task',offer['request_id']);ref=self._ref(binding,payload,source['input_revision'])
                                self.need(self._json_equal(ref,offer['source_ref']) and self._json_equal(ref,self.r['active_request_ref'])
                                    and self.v.digest(payload)==offer['payload_sha256'] and binding['selected'] and binding['binding_state']=='active'
                                    and source['context_generation']==offer['source_context_generation'] and target['context_generation']==offer['target_context_generation']
                                    and target['input_revision']==offer['target_input_revision'], 'STALE_REQUEST','Offer source/target/request changed before acceptance.')
                                # The original owner's pending barrier is checked under both owner guards.
                                proxy=copy.copy(self);proxy.f=copy.copy(self.f);proxy.r={**self.r,'host_session_key':source['host_session_key'],'agent_id':source['agent_id'],'task_run_id':source['task_run_id']};proxy.f.request=proxy.r
                                pending,_=proxy._pending(conn,source);self.need(not pending,'REQUEST_CAPTURE_PENDING','Original owner has newer unresolved input.')
                                self.need(conn.execute('SELECT 1 FROM pm_request_bindings WHERE task_run_id=? AND active_request_id=?',(target['task_run_id'],payload['id'])).fetchone() is None,
                                    'STALE_REQUEST','Target already has a binding; transfer replay requires the original operation identity.')
                                nextrev=self._binding_revision(self._bindings(conn))+1
                                link={k:copy.deepcopy(offer[k]) for k in ('source_run','source_owner','target_run','target_owner','request_id','source_ref')}
                                link['offer_receipt_id']=original['receipt_id'];link['input_confirmation']=confirmation
                                new=copy.deepcopy(payload);new['version']+=1;new['created_at']=self.c._timestamp();new['provenance']['current_run']=target['task_run_id'];new['provenance']['transfer_observation']=link
                                conn.pm_authorized=True;self._write_payload(conn,new)
                                conn.execute("UPDATE pm_request_bindings SET selected=0,binding_state='history',binding_revision=binding_revision+1 WHERE task_run_id=? AND active_request_id=?",(source['task_run_id'],payload['id']))
                                conn.execute('UPDATE pm_request_bindings SET selected=0,binding_revision=? WHERE task_run_id=? AND selected=1',(nextrev,target['task_run_id']))
                                values=dict(binding,task_run_id=target['task_run_id'],selected=1,binding_state='active',binding_revision=nextrev,capture_input_revision=target['input_revision'],completion_receipt_id=None,completion_record_version=None)
                                self.c._insert(conn,'pm_request_bindings',values)
                                newref=self._ref(values,new,target['input_revision'])
                                result={'mode':'accept','transfer':link,'active_request_ref':newref,'changed_requests':[newref],
                                    'transfer_authority_granted':True,'mutation_ready':False,'baseline_required':True}
                                validation={'project_id':self.r['project_id'],'owner':self.f._owner(),'mode':'accept','transfer':link}
                                for run in (source['task_run_id'],target['task_run_id']):
                                    conn.execute('UPDATE pm_task_runs SET baseline_required=1,request_recovered_generation=NULL,request_recovery_hash=NULL WHERE task_run_id=?',(run,))
                                    conn.execute('UPDATE pm_contexts SET revoked_at_ms=? WHERE task_run_id=? AND revoked_at_ms IS NULL',(self.c.now(),run))
                            conn.pm_authorized=True;self.c._clock_check(conn)
                            rid=self._store_receipt(conn,result,validation)
                            if self.r['mode']=='accept':
                                self.v.set_meta(conn,_key(self.v,target['task_run_id'],payload['id']),rid)
                                self.c._event(conn,rid,0,'request_transfer','task',new['id'],new['version'],after=new['scope'],extra={'source_run':source['task_run_id'],'target_run':target['task_run_id']})
                                self.c._enqueue(conn,rid,'projection_refresh',{'target':'INDEX.md'},{'revision':self.c.L._index_projection_state(conn)['source_revision']})
                                target=dict(conn.execute('SELECT * FROM pm_task_runs WHERE task_run_id=?',(target['task_run_id'],)).fetchone())
                                self.c._task_delivery(conn,rid,target,'request_transfer',{'active_request_ref':newref,'durable_receipt_id':rid})
                                result['follow_up']={'job_ids':[j[0] for j in conn.execute('SELECT job_id FROM pm_jobs WHERE receipt_id=? ORDER BY job_id',(rid,))],'state':'pending'}
                                conn.execute('UPDATE pm_commits SET result_json=? WHERE receipt_id=?',(self.v.canonical(result),rid))
                            self.result=result;self.tentative_receipt=dict(conn.execute('SELECT * FROM pm_commits WHERE receipt_id=?',(rid,)).fetchone())
                            self.c.fault('m2_transfer_before_commit',mode=self.r['mode']);self.remaining()
                    except Exception as error:
                        if getattr(error,'commit_state',None)=='committed':self.receipt=self.tentative_receipt
                        raise
                    else:self.receipt=self.tentative_receipt
            return response
        def decorate(self,response,error=None):
            response=request_module.RequestControl.decorate(self,response,error)
            response['data'].update(mutation_ready=False,effect_executed=False,external_action_authorized=False)
            return response
    return TransferControl
