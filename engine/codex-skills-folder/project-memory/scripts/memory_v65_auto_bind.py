# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Automatic exact chat/worktree shells; no prompt interpretation or authority.

Only the command adapter calls this helper. It uses existing guarded API2
bootstrap/binding operations, stable effect IDs and a distinct outer bootstrap
lock. No core owner/task lock is held across a child operation.
"""
from pathlib import Path
import json
import time
import uuid

# 6.6.0: what marks a shell this helper opened, and the only receipts an
# untouched shell can hold (no capture, save, checkpoint or lease).
AUTOMATIC_SOURCE='command:auto-task-shell-v1'
# 6.6.8 (G1): plus context_reset: a chat's SessionStart/compaction hooks reset the shell's
# context (host bookkeeping, nothing captured or saved), and such a shell was never closed.
SHELL_RECEIPTS=('task_open','task_bind','notice_bind','hook_event','request_notice','context_reset')
IDLE_MARK='pm_idle_closed_'
# 6.6.4: an INDEX job left queued this long, whose revision the published INDEX
# already includes, is marked done by whichever chat saves next.
COVERED_PROJECTION_AGE_MS=10*60*1000
# 7.6.0: a delivery that has waited this long, for a chat untouched this long, is obsolete.
STALE_DELIVERY_MS=7*24*60*60*1000


def _child(core,operation,request,deadline):
    child=type(core)(core.L,core.db,core.explicit_direct,clock=core.clock,
        fault_hook=core.fault_hook,allowed_roots=core.allowed_roots)
    remaining=child.remaining
    def bounded():
        child.deadline=min(child.deadline,deadline)
        return remaining()
    child.remaining=bounded
    return child.execute(operation,request)


def _tree(core,module,meta,owner,cwd):
    module.expect(owner.get('agent_id')=='root' and isinstance(owner.get('host_session_key'),str) and
        owner['host_session_key'].partition(':')[0] in {'codex','claude-code','openclaw'} and bool(owner['host_session_key'].partition(':')[2]),
        'IDENTITY_REQUIRED','Automatic binding requires an exact supported root chat.')
    module.expect(isinstance(cwd,str) and bool(cwd),'IDENTITY_REQUIRED','Hook cwd is missing.')
    root=Path(cwd).resolve()
    with core.connection(maintenance=True) as conn:
        current=module.metadata(conn)
        module.expect(all(current.get(k)==meta.get(k) for k in ('pm_project_id','pm_store_epoch')),
            'EPOCH_CHANGED','Project identity changed during automatic binding.')
        rows=conn.execute('SELECT * FROM pm_worktrees WHERE canonical_root=? AND active=1',(str(root),)).fetchall()
        module.expect(len(rows)==1,'SCOPE_MISMATCH','Automatic binding needs exactly one registered worktree root.')
        tree=dict(rows[0])
        module.expect(tree['project_id']==meta['pm_project_id'] and root.is_dir() and
            any(root==p or p in root.parents for p in core.allowed_roots),
            'SCOPE_MISMATCH','Registered worktree is unavailable or outside this project scope.')
        routing=module.load_module('pm650_auto_binding_contract','memory_v621_binding.py')
        domain=routing.domain(meta,owner,tree);key=routing.PREFIX+module.digest(domain)
        if key in current:
            try:task,binding=routing.resolve(core,module,conn,current,owner,str(root))
            except module.PMError:
                # 6.6.0: a shell closed for being idle reopens as a fresh shell.
                reopen=_idle_closed(core,module,conn,current,owner,root,routing)
                if reopen is None:raise
                return tree,domain,None,reopen
            return tree,domain,(task,binding),None
    return tree,domain,None,None


def _idle_closed(core,module,conn,meta,owner,root,routing):
    task,binding=routing.resolve(core,module,conn,meta,owner,str(root),inspection=True)
    if task['status']!='closed' or not meta.get(IDLE_MARK+module.digest(task['task_run_id'])):return None
    return {'closed_task_run_id':task['task_run_id'],'binding_revision':binding['revision']}


def idle_candidates(conn,module,cutoff,limit):
    """Untouched automatic shells with no activity since `cutoff` (oldest first)."""
    rows=conn.execute('''SELECT r.task_run_id FROM pm_task_runs r
        WHERE r.status='active' AND r.objective='' AND r.task_id LIKE 'TASK-AUTO-%' AND r.updated_at_ms<?
        AND NOT EXISTS (SELECT 1 FROM pm_commits c WHERE c.task_run_id=r.task_run_id
            AND (c.committed_at_ms>=? OR c.operation_type NOT IN ('''+','.join('?'*len(SHELL_RECEIPTS))+''')))
        AND NOT EXISTS (SELECT 1 FROM pm_request_bindings b WHERE b.task_run_id=r.task_run_id)
        AND NOT EXISTS (SELECT 1 FROM pm_leases l WHERE l.owner_task_run_id=r.task_run_id)
        ORDER BY r.updated_at_ms,r.task_run_id LIMIT ?''',(cutoff,cutoff)+SHELL_RECEIPTS+(limit,)).fetchall()
    found=[]
    for (run,) in rows:
        opened=conn.execute("SELECT validation_manifest_json FROM pm_commits WHERE task_run_id=? AND operation_type='task_open'",(run,)).fetchall()
        if len(opened)!=1:continue
        try:manifest=module.strict_loads(opened[0][0])
        except ValueError:continue
        if type(manifest) is dict and (manifest.get('identity_binding') or {}).get('source_ref')==AUTOMATIC_SOURCE:found.append(run)
    return found


def close_idle(core,module,request,hours,*,limit=24):
    """6.6.0: close untouched automatic shells idle for `hours`; retire their stuck jobs.

    A shell is a task this helper opened for a chat that never captured, saved,
    checkpointed or held a lease, so closing it loses nothing. Its own chat can
    never drain its jobs once gone, and no other chat may. The calling chat's own
    receipt records exactly what was closed; a chat that returns gets a fresh shell.
    """
    if hours<=0:return None
    now=core.now();cutoff=now-hours*3600000
    caller=request.get('task_run_id')
    def candidates(conn):
        # Never the calling chat's own run, whatever its state.
        return [run for run in idle_candidates(conn,module,cutoff,limit+1) if run!=caller][:limit]
    with core.connection(maintenance=True) as conn:
        if not candidates(conn):return None
    # API-2 internal writes use the maintenance admission (stores stay foundation_only).
    with core.connection(write=True,maintenance=True) as conn:
        current=module.metadata(conn)
        module.expect(current.get('pm_project_id')==request['project_id'] and current.get('pm_store_epoch')==request['store_epoch'],
            'EPOCH_CHANGED','Project identity changed before idle shells were closed.')
        runs=candidates(conn)
        if not runs:return None
        conn.pm_authorized=True
        owner=module.digest({k:request[k] for k in ('host_session_key','agent_id')})
        operation_id=str(uuid.uuid4());receipt='RCPT-'+str(uuid.uuid4())
        internal={'action':'close_idle_automatic_runs','idle_hours':hours,'task_run_ids':runs}
        result={'ok':True,'status':'idle_automatic_runs_closed','receipt_id':receipt,'store_epoch':request['store_epoch'],
                'data':{'action':'close_idle_automatic_runs','idle_hours':hours,'closed_task_run_ids':runs,'retired_jobs':0}}
        core._insert(conn,'pm_commits',{'receipt_id':receipt,'owner_key':owner,'operation_id':operation_id,
            'operation_type':'maintenance','task_run_id':None,'store_epoch':request['store_epoch'],
            'request_sha256':module.digest({'operation':'maintenance','request':internal}),'context_id':None,
            'validation_manifest_json':module.canonical({'project_id':request['project_id'],'owner':owner,
                'automatic_housekeeping':True,'action':'close_idle_automatic_runs'}),
            'result_json':module.canonical(result),'committed_at_ms':now})
        retired=0
        for ordinal,run in enumerate(runs):
            task=dict(conn.execute('SELECT * FROM pm_task_runs WHERE task_run_id=?',(run,)).fetchone())
            conn.execute("UPDATE pm_task_runs SET status='closed',baseline_required=1,updated_at_ms=? WHERE task_run_id=? AND status='active'",(now,run))
            conn.execute('UPDATE pm_contexts SET revoked_at_ms=? WHERE task_run_id=? AND revoked_at_ms IS NULL',(now,run))
            conn.execute('UPDATE sessions SET end_ts=? WHERE session_id=? AND end_ts IS NULL',(core._timestamp(now),task['durable_session_id']))
            stuck=conn.execute("""SELECT job_id,state FROM pm_jobs WHERE state IN ('queued','retry_wait','blocked')
                AND receipt_id IN (SELECT receipt_id FROM pm_commits WHERE task_run_id=?)""",(run,)).fetchall()
            for job in stuck:
                conn.execute('''UPDATE pm_jobs SET state='obsolete',result_json=?,claim_owner=NULL,claim_token=NULL,
                    claim_expires_at_ms=NULL,updated_at_ms=? WHERE job_id=? AND state=?''',
                    (module.canonical({'reason':'idle_automatic_run_closed','closed_by_receipt':receipt,'attempt_errors':[]}),
                     now,job['job_id'],job['state']))
            retired+=len(stuck)
            module.set_meta(conn,IDLE_MARK+module.digest(run),receipt)
            core._event(conn,receipt,ordinal,'task_closed',after=module.strict_loads(task['scope_json']),
                extra={'task_run_id':run,'reason':'idle_automatic_run','retired_jobs':len(stuck)})
        result['data']['retired_jobs']=retired
        conn.execute('UPDATE pm_commits SET result_json=? WHERE receipt_id=?',(module.canonical(result),receipt))
    return result['data']


SWEEP_AGAIN_SOON_SECONDS=30


def _sweep_stamp(core,request):
    import hashlib
    epoch=hashlib.sha256(str(request.get('store_epoch')).encode()).hexdigest()[:16]
    return Path(core.directory)/'runtime'/('housekeeping-sweep-'+epoch)


def sweep_due(core,request,minutes):
    """6.6.8 (F49): whether the store-wide tidy-up is due (at most once per `minutes` per store
    and epoch, shared by every process through one runtime stamp; 0 = after every save).
    One stat, no database connection. A missing, unreadable or future stamp means due."""
    if type(minutes) is not int or minutes<=0:return True
    try:stamp=_sweep_stamp(core,request).stat().st_mtime
    except OSError:return True
    age=time.time()-stamp
    return not 0<=age<minutes*60


def mark_swept(core,request,minutes,*,again_soon=False):
    """6.6.8 (F49): record a sweep; with again_soon (a step hit its limit or failed) the next
    one is due in about 30 s, so a backlog drains in steps. Never fails the caller."""
    if type(minutes) is not int or minutes<=0:return
    path=_sweep_stamp(core,request)
    try:
        path.parent.mkdir(parents=True,exist_ok=True)
        with open(path,'a'):pass
        when=time.time()-(max(0,minutes*60-SWEEP_AGAIN_SOON_SECONDS) if again_soon else 0)
        import os
        os.utime(path,(when,when))
    except OSError:pass


def _carries_checkpoint(payload_json,module):
    """A delivery whose payload holds a checkpoint keeps it even when it turns out obsolete
    (it is stored as history when it runs), so such a delivery is never retired here."""
    try:payload=module.strict_loads(payload_json)
    except ValueError:return True
    return type(payload) is not dict or 'checkpoint' in (payload.get('continuity_update') or {})


def waiting_deliveries(conn,module):
    """Waiting continuity deliveries by the task run their payload names (older task_open
    receipts do not record the run, so the payload is the reliable owner)."""
    found={}
    for row in conn.execute("""SELECT job_id,state,payload_json,claim_owner FROM pm_jobs WHERE kind='continuity_delivery'
            AND state IN ('queued','retry_wait','blocked','running')""").fetchall():
        try:payload=module.strict_loads(row['payload_json'])
        except ValueError:continue
        run=payload.get('task_run_id') if type(payload) is dict else None
        if isinstance(run,str):found.setdefault(run,[]).append(dict(row))
    return found


def idle_manual_candidates(conn,module,cutoff,limit):
    """6.6.7 (F42): task runs a chat opened itself (before 6.6 every chat did) and then left.

    Active, not an automatic shell, no activity and no receipt since `cutoff`, never bound
    to a request (so no unfinished request is closed), no lease, nothing running, and no
    waiting delivery that carries a checkpoint. Oldest first."""
    rows=conn.execute('''SELECT r.task_run_id FROM pm_task_runs r
        WHERE r.status='active' AND r.updated_at_ms<?
        AND NOT EXISTS (SELECT 1 FROM pm_commits c WHERE c.task_run_id=r.task_run_id AND c.committed_at_ms>=?)
        AND NOT EXISTS (SELECT 1 FROM pm_request_bindings b WHERE b.task_run_id=r.task_run_id)
        AND NOT EXISTS (SELECT 1 FROM pm_leases l WHERE l.owner_task_run_id=r.task_run_id)
        ORDER BY r.updated_at_ms,r.task_run_id LIMIT ?''',(cutoff,cutoff,limit*4)).fetchall()
    if not rows:return []
    deliveries=waiting_deliveries(conn,module)
    found=[]
    for (run,) in rows:
        opened=conn.execute("SELECT validation_manifest_json FROM pm_commits WHERE task_run_id=? AND operation_type='task_open'",(run,)).fetchall()
        if len(opened)==1:
            try:manifest=module.strict_loads(opened[0][0])
            except ValueError:manifest=None
            if type(manifest) is dict and (manifest.get('identity_binding') or {}).get('source_ref')==AUTOMATIC_SOURCE:
                continue
        jobs=deliveries.get(run,[])+[dict(r) for r in conn.execute("""SELECT state,claim_owner FROM pm_jobs WHERE receipt_id IN
            (SELECT receipt_id FROM pm_commits WHERE task_run_id=?) AND state IN ('queued','retry_wait','blocked','running')""",(run,))]
        if any(job['state']=='running' or job['claim_owner'] is not None for job in jobs):continue
        if any(_carries_checkpoint(job['payload_json'],module) for job in deliveries.get(run,[])):continue
        found.append(run)
        if len(found)>=limit:break
    return found


def close_idle_manual(core,module,request,days,*,limit=16):
    """6.6.7 (F42): close task runs a chat opened itself and then left for `days`.

    Before 6.6 every chat opened its own task, and nothing closed one whose chat never
    came back, so their continuity deliveries waited for good (hundreds in a real project:
    only the owning chat may run them). Only runs that were never bound to a request are
    closed, so no unfinished request changes. Their waiting continuity deliveries are
    marked obsolete (what running them would do once the run is closed); embeddings and
    INDEX jobs are left for their own paths. A chat that comes back gets a fresh task, as
    after an idle automatic shell. The calling chat's receipt records exactly what changed.
    """
    if days<=0:return None
    now=core.now();cutoff=now-days*86400000
    caller=request.get('task_run_id')
    def candidates(conn):
        return [run for run in idle_manual_candidates(conn,module,cutoff,limit+1) if run!=caller][:limit]
    with core.connection(maintenance=True) as conn:
        if not candidates(conn):return None
    with core.connection(write=True,maintenance=True) as conn:
        current=module.metadata(conn)
        module.expect(current.get('pm_project_id')==request['project_id'] and current.get('pm_store_epoch')==request['store_epoch'],
            'EPOCH_CHANGED','Project identity changed before idle task runs were closed.')
        runs=candidates(conn)
        if not runs:return None
        conn.pm_authorized=True
        owner=module.digest({k:request[k] for k in ('host_session_key','agent_id')})
        operation_id=str(uuid.uuid4());receipt='RCPT-'+str(uuid.uuid4())
        internal={'action':'close_idle_task_runs','idle_days':days,'task_run_ids':runs}
        result={'ok':True,'status':'idle_task_runs_closed','receipt_id':receipt,'store_epoch':request['store_epoch'],
                'data':{'action':'close_idle_task_runs','idle_days':days,'closed_task_run_ids':runs,'retired_jobs':0}}
        core._insert(conn,'pm_commits',{'receipt_id':receipt,'owner_key':owner,'operation_id':operation_id,
            'operation_type':'maintenance','task_run_id':None,'store_epoch':request['store_epoch'],
            'request_sha256':module.digest({'operation':'maintenance','request':internal}),'context_id':None,
            'validation_manifest_json':module.canonical({'project_id':request['project_id'],'owner':owner,
                'automatic_housekeeping':True,'action':'close_idle_task_runs'}),
            'result_json':module.canonical(result),'committed_at_ms':now})
        retired=0;deliveries=waiting_deliveries(conn,module)
        for ordinal,run in enumerate(runs):
            task=dict(conn.execute('SELECT * FROM pm_task_runs WHERE task_run_id=?',(run,)).fetchone())
            conn.execute("UPDATE pm_task_runs SET status='closed',baseline_required=1,updated_at_ms=? WHERE task_run_id=? AND status='active'",(now,run))
            conn.execute('UPDATE pm_contexts SET revoked_at_ms=? WHERE task_run_id=? AND revoked_at_ms IS NULL',(now,run))
            conn.execute('UPDATE sessions SET end_ts=? WHERE session_id=? AND end_ts IS NULL',(core._timestamp(now),task['durable_session_id']))
            waiting=[job for job in deliveries.get(run,[]) if job['state'] in ('queued','retry_wait','blocked') and job['claim_owner'] is None]
            for job in waiting:
                conn.execute('''UPDATE pm_jobs SET state='obsolete',result_json=?,claim_owner=NULL,claim_token=NULL,
                    claim_expires_at_ms=NULL,updated_at_ms=? WHERE job_id=? AND state=?''',
                    (module.canonical({'reason':'idle_task_run_closed','closed_by_receipt':receipt,'attempt_errors':[]}),
                     now,job['job_id'],job['state']))
            retired+=len(waiting)
            module.set_meta(conn,IDLE_MARK+module.digest(run),receipt)
            core._event(conn,receipt,ordinal,'task_closed',after=module.strict_loads(task['scope_json']),
                extra={'task_run_id':run,'reason':'idle_task_run','retired_jobs':len(waiting)})
        result['data']['retired_jobs']=retired
        conn.execute('UPDATE pm_commits SET result_json=? WHERE receipt_id=?',(module.canonical(result),receipt))
    return result['data']


def retire_settled_deliveries(core,module,request,*,limit=64):
    """6.6.7 (F42): continuity deliveries that running would only mark obsolete.

    A delivery for a task run that no longer exists, or that is closed (unless it is
    that run's own closing delivery), is marked obsolete by the delivery itself
    (_run_delivery_locked), but only its owning chat may run it, and that chat is gone.
    6.6.8 (G2): so is a delivery for an older context generation than its run's current one.
    Exactly those are marked obsolete here, unclaimed and unchanged, never one that carries
    a checkpoint or that the continuity store already recorded. The calling chat's
    maintenance receipt lists them; rows are kept. Only the durable store is written (no
    continuity backup, unlike running each delivery).
    """
    epoch=request['store_epoch']
    def owner_idle_since(conn,payload,task_updated):
        """7.6.0: the owning chat's last sign of life (its run, its saves, its messages), as the
        background chores' own idle rule reads it (memory_v65_background._owner_state)."""
        seen=[task_updated]
        if isinstance(payload.get('host_session_key'),str) and isinstance(payload.get('agent_id'),str):
            key=module.digest({'host_session_key':payload['host_session_key'],'agent_id':payload['agent_id']})
            seen.append(conn.execute('SELECT MAX(committed_at_ms) FROM pm_commits WHERE owner_key=?',(key,)).fetchone()[0])
            if module.table_exists(conn,'pm_input_events'):
                seen.append(conn.execute('SELECT MAX(observed_at_ms) FROM pm_input_events WHERE ingress_owner_key=?',
                                         (key,)).fetchone()[0])
        return max([t for t in seen if type(t) is int] or [0])
    def candidates(conn):
        now_ms=int(time.time()*1000)
        rows=conn.execute('''SELECT * FROM pm_jobs WHERE kind='continuity_delivery' AND state IN ('queued','retry_wait')
            AND claim_owner IS NULL AND claim_token IS NULL AND claim_expires_at_ms IS NULL AND store_epoch=?
            ORDER BY created_at_ms,job_id LIMIT ?''',(epoch,limit*8)).fetchall()
        found=[]
        for row in rows:
            job=dict(row)
            if _carries_checkpoint(job['payload_json'],module):continue
            payload=module.strict_loads(job['payload_json'])
            task=conn.execute('SELECT status,context_generation,updated_at_ms FROM pm_task_runs WHERE task_run_id=?',(payload.get('task_run_id'),)).fetchone()
            if task is None or (task[0]!='active' and payload.get('reason')!='task_close'):
                job['_reason']='task_run_not_active';found.append(job)
            elif type(payload.get('context_generation')) is int and type(task[1]) is int and payload['context_generation']<task[1]:
                # 6.6.8 (G2): the run has moved on to a newer context (a reset or compaction), and
                # running this delivery would only mark it obsolete (the rule in _run_delivery_locked).
                job['_reason']='older_context_generation';found.append(job)
            elif (type(job.get('created_at_ms')) is int and now_ms-job['created_at_ms']>=STALE_DELIVERY_MS
                  and now_ms-owner_idle_since(conn,payload,task[2])>=STALE_DELIVERY_MS):
                # 7.6.0: it has waited a week, and its chat has done nothing for a week. Seen on one
                # Mac: deliveries waiting for a chat's uncaptured message (read-only questions are left
                # uncaptured by design), so the chores never ran them and the watcher showed red for weeks.
                job['_reason']='waited_a_week';found.append(job)
            if len(found)>=limit:break
        return found
    with core.connection(maintenance=True) as conn:
        jobs=candidates(conn)
    if not jobs:return None
    with core.connection(plane='continuity') as conn:
        recorded={row[0] for row in conn.execute('SELECT delivery_id FROM pm_delivery_inbox WHERE store_epoch=? AND delivery_id IN ('
            +','.join('?'*len(jobs))+')',(epoch,*[job['job_id'] for job in jobs]))}
    if len(recorded)==len(jobs):return None
    with core.connection(write=True,maintenance=True) as conn:
        current=module.metadata(conn)
        module.expect(current.get('pm_project_id')==request['project_id'] and current.get('pm_store_epoch')==epoch,
            'EPOCH_CHANGED','Project identity changed before settled deliveries were marked.')
        fresh={job['job_id']:job for job in candidates(conn)}
        jobs=[fresh[job['job_id']] for job in jobs if job['job_id'] in fresh and job['job_id'] not in recorded
              and fresh[job['job_id']]['updated_at_ms']==job['updated_at_ms']]
        if not jobs:return None
        conn.pm_authorized=True;now=core._clock_check(conn)
        ids=[job['job_id'] for job in jobs]
        owner=module.digest({k:request[k] for k in ('host_session_key','agent_id')})
        operation_id=str(uuid.uuid4());receipt='RCPT-'+str(uuid.uuid4())
        data={'action':'retire_settled_deliveries','job_ids':ids,'reason':'task_run_not_active'}
        older=[job['job_id'] for job in jobs if job['_reason']=='older_context_generation']
        if older:
            # 6.6.8 (G2): name the deliveries retired for an older context generation.
            data.update(reason='certainly_obsolete',older_context_generation_job_ids=older)
        stale=[job['job_id'] for job in jobs if job['_reason']=='waited_a_week']
        if stale:
            # 7.6.0: and those that waited a week for a chat idle a week.
            data.update(reason='certainly_obsolete',waited_a_week_job_ids=stale)
        core._insert(conn,'pm_commits',{'receipt_id':receipt,'owner_key':owner,'operation_id':operation_id,
            'operation_type':'maintenance','task_run_id':None,'store_epoch':epoch,
            'request_sha256':module.digest({'operation':'maintenance','request':{'action':'retire_settled_deliveries','job_ids':ids}}),
            'context_id':None,'validation_manifest_json':module.canonical({'project_id':request['project_id'],'owner':owner,
                'automatic_housekeeping':True,'action':'retire_settled_deliveries'}),
            'result_json':module.canonical({'ok':True,'status':'settled_deliveries_retired','receipt_id':receipt,
                'store_epoch':epoch,'data':data}),'committed_at_ms':now})
        for job in jobs:
            try:previous=json.loads(job['result_json'] or '{}')
            except ValueError:previous={}
            payload=module.strict_loads(job['payload_json'])
            result={'task_run_id':payload.get('task_run_id'),'context_generation':payload.get('context_generation'),
                    'state':'obsolete','reason':job['_reason'],'retired_by_receipt':receipt,
                    'attempt_errors':previous.get('attempt_errors',[]) if type(previous) is dict else []}
            changed=conn.execute("""UPDATE pm_jobs SET state='obsolete',result_json=?,updated_at_ms=? WHERE job_id=?
                AND state=? AND updated_at_ms=? AND claim_owner IS NULL AND claim_token IS NULL AND claim_expires_at_ms IS NULL""",
                (module.canonical(result),now,job['job_id'],job['state'],job['updated_at_ms'])).rowcount
            module.expect(changed==1,'STALE_RECORD','A delivery changed while it was being marked.')
    return data


def covered_projection_waiting(conn,store_epoch,now_ms,*,min_age_ms=COVERED_PROJECTION_AGE_MS):
    """Cheap check: is an unclaimed INDEX job at least min_age_ms old still waiting?"""
    return conn.execute("SELECT 1 FROM pm_jobs WHERE kind='projection_refresh' AND state IN ('queued','retry_wait') "
        "AND claim_owner IS NULL AND claim_token IS NULL AND claim_expires_at_ms IS NULL AND store_epoch=? "
        "AND created_at_ms<=? LIMIT 1",(store_epoch,now_ms-min_age_ms)).fetchone() is not None


def retire_covered_projections(core,module,request,*,limit=8,min_age_ms=COVERED_PROJECTION_AGE_MS):
    """6.6.4: mark INDEX jobs done when the published INDEX already includes them.

    An INDEX job (projection_refresh) has one effect: INDEX.md includes its source
    revision. Each chat's jobs run after that chat's next save, so a chat that ends
    after a capture leaves its INDEX job queued for good. Once the published INDEX
    covers that revision (the same proof completion uses), the job's effect exists.
    Nothing is rendered or run. Only unclaimed jobs at least min_age_ms old are
    considered; each is re-read unchanged under the INDEX publication guard, and
    attempts, claim generation and retry time are kept, exactly as when a chat
    reuses an already published INDEX for its own job. Continuity deliveries,
    embeddings and jobs the INDEX does not cover are never touched. The calling
    chat's maintenance receipt records which jobs were marked.
    """
    now=core.now();cutoff=now-min_age_ms;epoch=request['store_epoch']
    def candidates(conn):
        rows=conn.execute(
            "SELECT * FROM pm_jobs WHERE kind='projection_refresh' AND state IN ('queued','retry_wait') "
            "AND claim_owner IS NULL AND claim_token IS NULL AND claim_expires_at_ms IS NULL AND store_epoch=? "
            "AND created_at_ms<=? ORDER BY created_at_ms,job_id LIMIT ?",(epoch,cutoff,limit)).fetchall()
        return [dict(row) for row in rows]
    def covered(conn,config,content_sha):
        state=core.L._index_projection_state(conn)
        if state is None:return None,[]
        jobs=[]
        for job in candidates(conn):
            try:target=json.loads(job['target_json'])
            except ValueError:continue
            if target=={'target':'INDEX.md'} and core._projection_covers(state,job,config,content_sha):jobs.append(job)
        return state,jobs
    with core.connection(maintenance=True) as conn:
        if not candidates(conn):return None
    target=core.directory/'INDEX.md'
    publication=core._guard(str(target)+'.publication')
    try:
        # File and configuration reads happen outside database ownership. The
        # publication guard excludes every supported INDEX publisher throughout.
        config=core.L.index_config(str(core.directory))
        try:content_sha=module.digest(target.read_bytes())
        except OSError:return None
        with core.connection(maintenance=True) as conn:
            _,jobs=covered(conn,config,content_sha)
            if not jobs:return None
        fresh_config=core.L.index_config(str(core.directory))
        try:fresh_sha=module.digest(target.read_bytes())
        except OSError:return None
        if fresh_config['config_sha256']!=config['config_sha256'] or fresh_sha!=content_sha:return None
        with core.connection(write=True,maintenance=True,publish_unchanged=False) as conn:
            current=module.metadata(conn)
            module.expect(current.get('pm_project_id')==request['project_id'] and current.get('pm_store_epoch')==epoch,
                'EPOCH_CHANGED','Project identity changed before covered INDEX jobs were marked.')
            state,jobs=covered(conn,config,content_sha)
            if not jobs:return None
            conn.pm_authorized=True;now=core._clock_check(conn)
            ids=[job['job_id'] for job in jobs]
            owner=module.digest({k:request[k] for k in ('host_session_key','agent_id')})
            operation_id=str(uuid.uuid4());receipt='RCPT-'+str(uuid.uuid4())
            internal={'action':'retire_covered_projection_jobs','job_ids':ids}
            data={'action':'retire_covered_projection_jobs','job_ids':ids,
                  'published_revision':state['projected_revision'],'reason':'covered_by_published_index'}
            core._insert(conn,'pm_commits',{'receipt_id':receipt,'owner_key':owner,'operation_id':operation_id,
                'operation_type':'maintenance','task_run_id':None,'store_epoch':epoch,
                'request_sha256':module.digest({'operation':'maintenance','request':internal}),'context_id':None,
                'validation_manifest_json':module.canonical({'project_id':request['project_id'],'owner':owner,
                    'automatic_housekeeping':True,'action':'retire_covered_projection_jobs'}),
                'result_json':module.canonical({'ok':True,'status':'covered_projection_jobs_retired','receipt_id':receipt,
                    'store_epoch':epoch,'data':data}),'committed_at_ms':now})
            for job in jobs:
                try:previous=json.loads(job['result_json'] or '{}')
                except ValueError:previous={}
                result={'published_revision':state['projected_revision'],'config_sha256':config['config_sha256'],
                        'content_sha256':content_sha,'reused_current_projection':True,'covered_by_published_index':True,
                        'retired_by_receipt':receipt,'scheduled_retry_at_ms':job['available_at_ms'],
                        'attempt_errors':previous.get('attempt_errors',[]) if type(previous) is dict else []}
                changed=conn.execute("""UPDATE pm_jobs SET state='succeeded',result_json=?,last_error_json=NULL,updated_at_ms=?
                    WHERE job_id=? AND state=? AND updated_at_ms=? AND claim_owner IS NULL AND claim_token IS NULL
                    AND claim_expires_at_ms IS NULL""",
                    (module.canonical(result),now,job['job_id'],job['state'],job['updated_at_ms'])).rowcount
                module.expect(changed==1,'STALE_RECORD','An INDEX job changed while it was being marked.')
        return data
    finally:core.L._release_io_guard(publication)


def ensure_bound(core,module,meta,owner,cwd,*,explicit_run=None):
    module.expect(explicit_run is None,'OWNER_MISMATCH',
        'An explicit task hint needs its matching binding; automatic creation will not replace it.')
    tree,domain,existing,reopen=_tree(core,module,meta,owner,cwd)
    if existing:return *existing,{'created':False,'mode':'existing_exact_binding'}
    foundation_module=module.load_module('pm650_auto_binding_foundation','memory_v62.py')
    foundation=foundation_module.Foundation(core,vars(module))
    domain_hash=module.digest(domain)
    deadline=min(core.deadline,time.monotonic()+5)
    old_deadline=core.deadline;core.deadline=deadline
    try:
        with foundation._guard(core.directory/'runtime/coordination'/('automatic-binding-'+domain_hash)):
            tree,domain,existing,reopen=_tree(core,module,meta,owner,cwd)
            if existing:return *existing,{'created':False,'mode':'existing_exact_binding'}
            # A reopened shell needs its own effect IDs; the closed one keeps its history.
            seed=module.canonical(domain) if reopen is None else module.canonical([domain,'reopen',reopen['closed_task_run_id']])
            open_op=str(uuid.uuid5(uuid.NAMESPACE_URL,'pm650-open:'+seed))
            bind_op=str(uuid.uuid5(uuid.NAMESPACE_URL,'pm650-bind:'+seed))
            task_id='TASK-AUTO-'+domain_hash[:32]
            # Keep accepted historical IDs byte-for-byte, including a bootstrap
            # committed before its binding. A bare digest can coincidentally
            # match a numeric privacy pattern; task_open validates this before
            # committing, so only those refused generated IDs need UUID encoding.
            try:foundation._privacy_identifier(task_id,'task_id')
            except module.PMError as error:
                if error.code!='UNSAFE_NOTICE_METADATA':raise
                task_id='TASK-AUTO-'+open_op
                foundation._privacy_identifier(task_id,'task_id')
            common={'api_version':2,'request_id':str(uuid.uuid4()),'project_id':meta['pm_project_id'],
                'store_epoch':meta['pm_store_epoch'],**owner,'deadline_ms':5000}
            request={**common,'operation_id':open_op,'task_id':task_id,
                'worktree_id':tree['worktree_id'],'context_generation':0,
                'expected_worktree_sha256':core._worktree_fingerprint(tree),
                'identity_binding':{'mode':'host_explicit','host':owner['host_session_key'].partition(':')[0],'source_ref':'command:auto-task-shell-v1'},
                'capture_state':'awaiting_capture',
                'scope':{'level':'task','project_id':meta['pm_project_id'],'task_id':task_id,
                    'worktree_id':tree['worktree_id'],'branch_ref':tree['branch_ref'],
                    'observed_commit':tree['observed_commit']}}
            opened=_child(core,'task_open',request,deadline)
            module.expect(opened.get('ok') is True and opened.get('commit_state')=='committed',
                'AUTO_BIND_PENDING','Task bootstrap is unresolved; retry the same chat/worktree identity.')
            run=opened['data']['task_run_id']
            core.fault('pm65_auto_task_opened',task_run_id=run,operation_id=open_op)
            binding=_child(core,'task_bind',{**common,'request_id':str(uuid.uuid4()),'operation_id':bind_op,
                'task_run_id':run,'context_generation':opened['data']['context_generation'],
                'worktree_id':tree['worktree_id'],'expected_worktree_sha256':request['expected_worktree_sha256'],
                'expected_binding_revision':0 if reopen is None else reopen['binding_revision']},deadline)
            module.expect(binding.get('ok') is True and binding.get('commit_state')=='committed',
                'AUTO_BIND_PENDING','Exact task binding is unresolved; keep the original bootstrap identity.')
            core.fault('pm65_auto_task_bound',task_run_id=run,operation_id=bind_op)
            _,_,existing,_=_tree(core,module,meta,owner,cwd)
            module.expect(existing is not None and existing[0]['task_run_id']==run,
                'RECOVERY_REQUIRED','New task binding could not be independently resolved.')
            return *existing,{'created':not bool(opened.get('replayed')),'mode':'automatic_exact_binding',
                'reopened_after_idle':reopen['closed_task_run_id'] if reopen else None,
                'capture_state':'awaiting_capture','task_open_receipt_id':opened.get('receipt_id'),
                'task_bind_receipt_id':binding.get('receipt_id'),'objective_written':False,
                'native_host_qualified':False,'current_input_confirmed':False,'mutation_ready':False}
    finally:core.deadline=old_deadline


def bind_current_notice(core,module,meta,owner,task,notice):
    """Bind only the just-persisted native notice; leave its meaning pending.

    notice_bind's confirmed flag selects an exact event/run. It is not a human
    current-input attestation and grants no source or external-effect authority.
    """
    module.expect(notice.get('ok') is True and notice.get('notice_persisted') is True and
        notice.get('notice_imported') is True,'NOTICE_NOT_FOUND',
        'Automatic binding requires the actual persisted and imported prompt notice.')
    foundation_module=module.load_module('pm650_auto_notice_foundation','memory_v62.py')
    foundation=foundation_module.Foundation(core,vars(module))
    common={'api_version':2,'request_id':str(uuid.uuid4()),'project_id':meta['pm_project_id'],
        'store_epoch':meta['pm_store_epoch'],**owner,'deadline_ms':5000}
    # Supported inspection authenticates the envelope under the exact owner.
    # It is the hook's own bookkeeping read and never reaches the model, so it
    # is not billed to a recovery allowance. The visible notice that follows
    # is still accounted (or withheld) by the recovery card path.
    previous=getattr(core,'pm65_recovery_internal',False)
    core.pm65_recovery_internal=True
    try:result=foundation.execute('notice_status',{**common,'event_id':notice['data']['event_id']})
    finally:core.pm65_recovery_internal=previous
    data=result.get('data',{});accounting=data.get('recovery_accounting') or {}
    module.expect(result.get('ok') is True,'NOTICE_NOT_FOUND','Inspect the exact current notice before binding.',
        details={'notice_inspection':{'error':(result.get('error') or {}).get('code'),
            'recovery_output_managed':bool(accounting.get('recovery_id') or data.get('recovery_id'))}})
    _,body=foundation._lookup_notice(notice['data']['event_id'])
    hinted=body['first_observation']['task_run_id']
    module.expect(hinted in (None,task['task_run_id']),'OWNER_MISMATCH',
        'This prompt notice was observed for a different task; no automatic rebind.')
    if hinted==task['task_run_id']:return {'bound':True,'already_observed':True}
    op=str(uuid.uuid5(uuid.NAMESPACE_URL,'pm650-notice-bind:'+module.canonical([
        meta['pm_project_id'],meta['pm_store_epoch'],owner,notice['data']['event_id'],task['task_run_id']])))
    bound=_child(core,'notice_bind',{**common,'operation_id':op,'event_id':notice['data']['event_id'],
        'expected_envelope_sha256':notice['data']['envelope_sha256'],
        'task_run_id':task['task_run_id'],'confirmed':True},time.monotonic()+5)
    module.expect(bound.get('ok') is True and bound.get('commit_state')=='committed',
        'AUTO_BIND_PENDING','Current notice binding is unresolved; do not capture a different notice.')
    return {'bound':True,'receipt_id':bound.get('receipt_id'),'capture_state':'pending',
        'current_input_confirmed':False,'mutation_ready':False}
