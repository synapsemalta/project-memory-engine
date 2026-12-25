# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Consolidation prerequisite for request completion; no working-store writes.

Full-history inspection streams bounded pages and is deadline-limited. Explicit
deferral holds the entire exact task history without asserting its item states.
"""
import copy
import hashlib
from memory_v65_consolidation_items import catalog
from memory_v65_consolidation_store import enabled,inspect_item
from memory_v65_consolidation_config import settings

CPIDS="""SELECT p.checkpoint_id FROM checkpoints p LEFT JOIN pm_checkpoint_meta m ON m.checkpoint_id=p.checkpoint_id
    WHERE m.task_run_id=? OR json_extract(p.payload_json,'$.task_run_id')=?"""


def fingerprint(control):
    """Pin this task's complete working evidence without returning its contents."""
    c,v,r=control.c,control.v,control.r;run=r['task_run_id'];digest=hashlib.sha256()
    domains=[('checkpoints','checkpoint_id',CPIDS,(run,run)),
        ('pm_checkpoint_meta','checkpoint_id',CPIDS,(run,run)),
        ('pm65_consolidation_checkpoints','checkpoint_id',CPIDS,(run,run)),
        ('pm_continuity_receipts','task_run_id','SELECT ?', (run,)),
        ('pm65_consolidation_passes','task_run_id','SELECT ?', (run,))]
    items='SELECT origin_key FROM pm65_consolidation_items WHERE checkpoint_id IN ('+CPIDS+')'
    domains.extend((name,'origin_key',items,(run,run)) for name in
        ('pm65_consolidation_items','pm65_consolidation_decisions','pm65_consolidation_lineage','pm65_consolidation_anchor_items'))
    domains.extend((name,'anchor_id',CPIDS,(run,run)) for name in
        ('pm65_consolidation_anchors','pm65_consolidation_anchor_policy'))
    domains.extend((name,'pass_id','SELECT pass_id FROM pm65_consolidation_passes WHERE task_run_id=?',(run,))
        for name in ('pm65_consolidation_batches','pm65_consolidation_retirements'))
    with c.connection(plane='continuity',maintenance=True) as conn:
        c._assert_continuity(conn)
        for table,key,select,args in domains:
            c.remaining()
            if not v.table_exists(conn,table):continue
            digest.update(table.encode()+b'\n')
            # Primary rows are stable; rowid also orders multi-column histories.
            for row in conn.execute('SELECT * FROM '+table+' WHERE '+key+' IN ('+select+') ORDER BY rowid',args):
                c.remaining();digest.update(v.canonical(dict(row)).encode()+b'\n')
    return digest.hexdigest()


def inspect(control):
    c,v,r=control.c,control.v,control.r;choice=r.get('consolidation')
    active=enabled(control)
    if not active:
        control.need(choice is None,'CONSOLIDATION_DISABLED','Enable consolidation before requesting its completion decision.')
        return None
    with c.connection(plane='continuity',maintenance=True) as conn:
        c._assert_continuity(conn)
        count=conn.execute('SELECT COUNT(*) FROM pm_checkpoint_meta WHERE task_run_id=?',(r['task_run_id'],)).fetchone()[0]
    base={'format':1,'scope':'entire_exact_task_checkpoint_history','task_run_id':r['task_run_id'],
        'context_generation':r['context_generation'],'active_request_ref':copy.deepcopy(r['active_request_ref']),
        'choice':choice or 'not_required','explicit_choice':choice is not None,
        'checkpoints_observed':count,'items_preserved':True,'working_store_modified':False,
        'source_effect_executed':False,'observed_ms':c.now()}
    if choice=='deferred':
        return dict(base,inspection='metadata_only_deferral',pending_items=None,review_complete=False,
            held_scope='all_existing_task_origins_including_uninspected_history',inventory_sha256=None)
    checkpoint_reader=v.load_module('pm650_completion_checkpoint','memory_v62_checkpoint.py')
    from memory_v65_consolidation_promotion import validate_queue_item
    from memory_v65_consolidation_config import park_cutoff, parked
    cutoff=park_cutoff(control)
    digest=hashlib.sha256();counts={};total=0;pending=0;verified=0;legacy=0;after=''
    while True:
        c.remaining()
        with c.connection(plane='continuity',maintenance=True) as conn:
            c._assert_continuity(conn)
            rows=conn.execute('SELECT checkpoint_id FROM checkpoints WHERE checkpoint_id IN ('+CPIDS+
                ') AND checkpoint_id>? ORDER BY checkpoint_id LIMIT 32',
                (r['task_run_id'],r['task_run_id'],after)).fetchall()
        if not rows:break
        for row in rows:
            c.remaining();after=row[0];saved=checkpoint_reader.read_exact(control,after);p=saved['payload']
            digest.update(v.canonical({'checkpoint_id':after,'payload_sha256':saved['checkpoint']['payload_sha256']}).encode()+b'\n')
            if p['payload_version']!=3:legacy+=1;continue
            control.need(p['context_generation']<=r['context_generation'],'REQUEST_RECOVERY_INCOMPLETE','Future-generation checkpoint cannot satisfy completion.')
            try:origin=catalog(after,saved['checkpoint']['payload_sha256'],p,project_id=r['project_id'],task_run_id=r['task_run_id'])
            except (ValueError,TypeError,UnicodeError):control.need(False,'REQUEST_RECOVERY_INCOMPLETE','Checkpoint origin integrity failed.')
            verified+=1
            for item in origin['items']:
                c.remaining()
                with c.connection(plane='continuity',maintenance=True) as conn:
                    c._assert_continuity(conn);state=inspect_item(control,conn,item)
                    is_parked=parked(conn,item,cutoff)
                state=validate_queue_item(control,state) if state is not None else {'disposition':'undecided','consolidation_state':'undecided'}
                effective=state.get('consolidation_state',state['disposition'])
                if is_parked and effective=='undecided':
                    effective='parked';state=dict(state,parked=True)
                counts[effective]=counts.get(effective,0)+1;total+=1
                pending+=int(effective not in {'kept_provisional','rejected','superseded','conflict','read_back','parked'})
                digest.update(v.canonical({'origin_key':item['origin_key'],'state':state}).encode()+b'\n')
    # A detached metadata/ledger row cannot silently disappear from a full audit.
    with c.connection(plane='continuity',maintenance=True) as conn:
        c._assert_continuity(conn)
        control.need(conn.execute('SELECT 1 FROM pm_checkpoint_meta m LEFT JOIN checkpoints p ON p.checkpoint_id=m.checkpoint_id WHERE m.task_run_id=? AND p.checkpoint_id IS NULL LIMIT 1',
            (r['task_run_id'],)).fetchone() is None,'REQUEST_RECOVERY_INCOMPLETE','Checkpoint history has detached metadata.')
        if v.table_exists(conn,'pm65_consolidation_checkpoints'):
            control.need(conn.execute('SELECT 1 FROM pm65_consolidation_checkpoints m LEFT JOIN checkpoints p ON p.checkpoint_id=m.checkpoint_id WHERE m.task_run_id=? AND p.checkpoint_id IS NULL LIMIT 1',
                (r['task_run_id'],)).fetchone() is None,'REQUEST_RECOVERY_INCOMPLETE','Origin history lost its original checkpoint.')
    result=dict(base,inspection='full_verified_history',verified_checkpoints=verified,legacy_checkpoints=legacy,
        candidate_items=total,pending_items=pending,dispositions=counts,review_complete=pending==0,
        inventory_sha256=digest.hexdigest(),working_evidence_sha256=fingerprint(control))
    control.completion_consolidation=result
    control.need(pending==0,'CONSOLIDATION_DECISION_REQUIRED' if choice is None else 'CONSOLIDATION_INCOMPLETE',
        str(pending)+' checkpoint note(s) of this chat still wait. Sort them in a pass ('+
        str(settings(control)['consolidation_max_items_per_pass'])+' a pass, 10 a call; memory_consolidation_queue with waiting_only '
        'true lists them), then complete with consolidation=done. If a pass was done and others still wait, '
        'consolidation=deferred completes too: they stay in the queue.')
    return result


def recheck(control,observed):
    control.need(enabled(control)==(observed is not None),'STALE_EVIDENCE','Consolidation policy changed during completion.')
    if observed is not None and observed['inspection']=='full_verified_history':
        control.need(fingerprint(control)==observed['working_evidence_sha256'],
            'STALE_EVIDENCE','Working checkpoint or consolidation evidence changed before completion acceptance.')


def historical(control,observed,stored):
    """A recorded completion choice is history, never a new consolidation grant."""
    if observed is None:
        control.need(stored is None,'REQUEST_RECOVERY_INCOMPLETE','Completion consolidation statement has no original observation.')
        return None
    control.need(type(observed) is dict and control._json_equal(observed,stored) and
        observed.get('format')==1 and observed.get('choice') in {'done','deferred','not_required'} and
        observed.get('items_preserved') is True and observed.get('working_store_modified') is False and
        (observed.get('choice')=='deferred' and observed.get('review_complete') is False or
         observed.get('choice')!='deferred' and observed.get('review_complete') is True and observed.get('pending_items')==0),
        'REQUEST_RECOVERY_INCOMPLETE','Completion consolidation statement is missing or inconsistent.')
    return {**copy.deepcopy(observed),'historical_completion_decision':True,'current_consolidation_authority':False}
