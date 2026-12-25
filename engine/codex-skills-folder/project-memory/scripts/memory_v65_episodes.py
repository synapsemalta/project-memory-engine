# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Compaction/restart episode decisions without I/O or semantic authority.

A new chat (startup) or a cleared one (clear) opens a recovery; a resumed or
forked chat keeps its own history and does not.

The caller serializes exact-chat observations and persists all returned episode
updates before executing any reset. A reset is requested only for a confirmed
episode and always uses its fixed operation UUID.
"""
from __future__ import annotations
import copy
import uuid

ACTIVITY_EVENTS={'PostToolUse','PostToolBatch','UserPromptSubmit','Stop','Interrupt','PreModelSwitch','PostModelSwitch'}
EVENTS=ACTIVITY_EVENTS|{'PreCompact','PostCompact','SessionStart','Meter'}


def observe(previous,event,meter,*,watch_key,now_ms):
    if not isinstance(watch_key,str) or not watch_key or len(watch_key)>256:
        raise ValueError('Exact watch key required.')
    if type(now_ms) is not int or now_ms<0:raise ValueError('Invalid observation time.')
    name=event.get('event')
    restart=name=='SessionStart' and event.get('source') in ('startup','clear')
    # resume/fork: the host restored this chat's own history, so nothing was lost.
    resumed=name=='SessionStart' and event.get('source') in ('resume','fork')
    if name not in EVENTS:raise ValueError('Unsupported episode event.')
    s=copy.deepcopy(previous or {})
    if s and (s.get('format')!=1 or s.get('watch_key')!=watch_key):
        raise ValueError('Episode cursor belongs to another format or watch key.')
    s.setdefault('format',1);s.setdefault('watch_key',watch_key)
    s.setdefault('activity',0);s.setdefault('sequence',0)
    s.setdefault('recovery_due',False)
    updated={};resets=[];transition=None
    latest=s.get('latest_episode')
    sample=meter.get('sample')
    fresh=bool(meter.get('available') is True and meter.get('fresh') is True and
        isinstance(sample,dict) and type(sample.get('sequence')) is int and sample['sequence']>=0 and
        type(sample.get('used_tokens')) is int and sample['used_tokens']>=0)
    sample=sample if fresh else None
    cursor=meter.get('cursor') or {}
    file_id=cursor.get('file_identity') if isinstance(cursor,dict) else None
    marker=meter.get('last_compaction_offset')
    marker_known=bool(file_id is not None and meter.get('caught_up') is True and
        not meter.get('malformed_records') and not meter.get('skipped_record_bytes') and
        (marker is None or (type(marker) is int and marker>=0)))
    prior_marker=s.get('marker')
    same_file=bool(prior_marker and prior_marker['file_identity']==file_id)
    marker_new=bool(marker_known and same_file and marker is not None and
        (prior_marker['offset'] is None or marker>prior_marker['offset']))
    sample_key=[file_id,sample['sequence']] if sample else None
    sample_new=bool(sample and sample_key!=s.get('sample_key'))
    before_sample=s.get('last_sample')
    drop=bool(sample_new and before_sample and sample['used_tokens']<before_sample['used_tokens'])
    if name in ACTIVITY_EVENTS or sample_new or marker_new:s['activity']+=1
    activity=s['activity']
    original_pending=bool(latest and latest['state']=='pending')
    pre_after_marker=bool(name=='PreCompact' and original_pending and marker_new)

    def save(ep):
        nonlocal latest
        ep['updated_ms']=now_ms
        updated[ep['episode_id']]=copy.deepcopy(ep)
        latest=ep;s['latest_episode']=ep

    def signal(ep,kind):
        ep['signals'][kind]=min(2**53,ep['signals'].get(kind,0)+1)
        ep['last_signal_activity']=activity
        save(ep)

    def create(kind):
        seq=s['sequence']+1;s['sequence']=seq
        identity=str(uuid.uuid5(uuid.NAMESPACE_URL,'pm650-episode:'+watch_key+':'+str(seq)))
        ep={'episode_id':identity,'seq':seq,'state':'pending','opened_by':kind,
            'signals':{},'trigger':event.get('trigger') if event.get('trigger') in ('manual','auto') else 'unknown',
            'turn_ref':event.get('turn_id'),'pre_sample_seq':before_sample.get('sequence') if before_sample else None,
            'pre_occupancy':before_sample.get('used_tokens') if before_sample else None,
            'marker_baseline':copy.deepcopy(prior_marker),'marker_seen':None,
            'post_sample_seq':None,'post_occupancy':None,'opened_activity':activity,
            'last_signal_activity':activity,'pending_activity_events':0,'first_signal_ms':now_ms,
            'confirmed_ms':None,'closed_ms':None,'reset_operation_id':str(uuid.uuid5(uuid.UUID(identity),'reset')),
            'reset_receipt_id':None,'inferred':False}
        # A fresh pre-compaction reading is a better baseline than the preceding one.
        if kind in {'PreCompact','SessionStartRestart'} and sample:
            ep.update(pre_sample_seq=sample['sequence'],pre_occupancy=sample['used_tokens'])
        signal(ep,kind)
        return ep

    def confirm(ep,kind,*,inferred=False,record_signal=True):
        nonlocal transition
        if ep['state']=='pending':
            ep.update(state='confirmed',confirmed_ms=now_ms,inferred=inferred)
            if marker_new:ep['marker_seen']={'file_identity':copy.deepcopy(file_id),'offset':marker}
            s['recovery_due']=True;transition='overtaken'
            resets.append(ep['episode_id'])
        if record_signal:signal(ep,kind)
        else:save(ep)

    def close_pending(reason):
        nonlocal transition
        latest.update(state=reason,closed_ms=now_ms)
        save(latest)
        if reason=='not_completed':transition='delivered'

    # A newly seen marker is completion evidence even when lifecycle hooks were lost.
    if marker_new:
        new=not latest or latest['state']!='pending'
        if new:latest=create('Marker')
        confirm(latest,'Marker',record_signal=not new)
    if name=='PreCompact':
        if latest and latest['state']=='pending':
            signal(latest,'PreCompact')
        elif pre_after_marker or not latest or activity>latest['last_signal_activity']:
            latest=create('PreCompact')
        else:
            signal(latest,'PreCompact')  # Late duplicate after completion; no new reset.
        if event.get('blocked_by_own_hook') is True and latest['state']=='pending':
            close_pending('blocked')
    elif name=='PostCompact' or (name=='SessionStart' and event.get('source')=='compact'):
        kind='PostCompact' if name=='PostCompact' else 'SessionStartCompact'
        if latest and latest['state']=='pending':
            confirm(latest,kind,inferred=not marker_new and not drop)
        elif latest and activity==latest['last_signal_activity']:
            signal(latest,kind)
        else:
            # Known unchanged markers AND known non-dropping usage contradict a
            # new compaction, even if a late completion hook followed tool activity.
            contradiction=bool(latest and marker_known and same_file and not marker_new and
                sample and before_sample and not drop)
            if contradiction:
                signal(latest,kind)
            else:
                latest=create(kind);confirm(latest,kind,inferred=not marker_new and not drop,record_signal=False)
    elif restart:
        if latest and latest['state']=='pending':close_pending('not_completed')
        kind='SessionStart'+event['source'].capitalize()
        if marker_new:
            # Preserve actual compaction completion evidence and attach the
            # restart to its already-reserved reset. Repeating either companion
            # signal without new activity cannot create a second generation.
            signal(latest,'SessionStartRestart');signal(latest,kind)
        elif (latest and 'SessionStartRestart' in latest['signals'] and
                latest['state'] in {'confirmed','recovering','recovered'} and
                activity==latest['last_signal_activity']):
            signal(latest,kind)
        else:
            latest=create('SessionStartRestart')
            confirm(latest,kind)
    elif resumed:
        # No recovery is opened for a restored chat: its context is intact, and
        # treating it as a reset would size a recovery against a full window.
        # A compaction that completed meanwhile was caught by the marker above;
        # one that never completed is closed.
        kind='SessionStart'+event['source'].capitalize()
        if marker_new:signal(latest,kind)
        elif latest and latest['state']=='pending':close_pending('not_completed')
    elif name in ACTIVITY_EVENTS and latest and latest['state']=='pending':
        latest['pending_activity_events']+=1
        if sample_new and latest['pre_occupancy'] is not None and sample['used_tokens']>=latest['pre_occupancy'] and not marker_new:
            close_pending('not_completed')
        elif not sample and not marker_known and latest['pending_activity_events']>=3:
            close_pending('unconfirmed_stale')
        else:save(latest)
    if latest and latest['state'] in ('confirmed','recovering','recovered') and sample_new and latest['post_sample_seq'] is None:
        if sample['sequence']!=latest['pre_sample_seq']:
            latest.update(post_sample_seq=sample['sequence'],post_occupancy=sample['used_tokens'])
            save(latest)
    if marker_known:s['marker']={'file_identity':copy.deepcopy(file_id),'offset':marker}
    if sample:
        s['sample_key']=sample_key;s['last_sample']={'sequence':sample['sequence'],'used_tokens':sample['used_tokens']}
    s['episode_pending']=bool(latest and latest['state']=='pending')
    return {'state':s,'episodes':list(updated.values()),'reset_episode_ids':resets,
        'episode_pending':s['episode_pending'],'recovery_due':s['recovery_due'],
        'request_transition':transition}
