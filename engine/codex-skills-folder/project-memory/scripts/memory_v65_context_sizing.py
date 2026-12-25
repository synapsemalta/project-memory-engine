# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Read-only context sizing from this exact task's fresh meter observation.

This is an optional-content target, not a hard bound on required instructions or
proof of remaining host context. It never creates watch state or trusts caller
JSON as a meter. Open recoveries retain their separate shared hard allowance.
"""
from memory_v65_config import parse, floor_fraction

MAX_OPTIONAL_TARGET = 256 * 1024


def baseline_headroom(control, snapshot):
    """Hold space before optional summaries, without attesting or preparing.

The full current request, mandatory records and saved source evidence determine
this conservative estimate. The fixed part covers context metadata, cursor,
input/evidence envelopes, final preflight growth and both delivery wrappers.
Later input, sources or trusted reconciliation results can still change size;
the real prepare_context preflight remains the only fit/authority decision.
Nothing here is a delivery reservation, receipt, context or confirmation.
"""
    selected = snapshot.get('selected_request')
    if selected is None: return None
    c,v = control.c,control.v
    with c.connection(maintenance=True) as conn:
        _,_,scope = control._read_task(conn)
        _,required,required_hash = c._required(conn,scope)
    request = selected['request']
    material = {'selected_request':selected,'request':request,
        'condition_manifest':request['completion_conditions'],'required':required,
        'checkpoint':snapshot.get('checkpoint'),
        'source_observations':snapshot.get('source_observations',[]),
        'source_reservation_observations':snapshot.get('source_reservation_observations',[]),
        'reconciliation_inputs':{'actions':selected.get('actions',[]),
            'source_observations':snapshot.get('source_observations',[]),
            'outputs':request['required_outputs'],'conditions':request['completion_conditions']}}
    checkpoint = snapshot.get('checkpoint') or {}
    details = checkpoint.get('working_details') or {}
    # A hash reference to a short field may be larger than its inline value.
    # Reserve for that growth without claiming the package has been delivered.
    ref_padding = sum(max(0,400+len(k.encode())-len(v.canonical(value).encode()))
                      for k,value in details.items())
    return {'bytes':len(v.canonical(material).encode())+ref_padding+8192,
            'required_set_hash':required_hash,'basis':'current_snapshot_conservative_estimate',
            'future_fit_guaranteed':False}


def capacity_observation(state, generation, now_ms, *, stale_ms=600000, optional_fraction=0.05):
    if state.get('context_generation') != generation:
        return None
    if state.get('meter_available') is not True or state.get('meter_fresh') is not True:
        return None
    sample = state.get('last_sample') or {}
    if type(sample) is not dict: return None
    window, used, when = (sample.get(k) for k in ('window_tokens','used_tokens','timestamp_ms'))
    # 6.7.1: the chat's real room; the checkpoint cap (effective_capacity_tokens) is only
    # how often to checkpoint. Older state without the new field keeps the old value.
    effective = state.get('context_capacity_tokens', state.get('effective_capacity_tokens'))
    if any(type(x) is not int for x in (window,used,when,effective)):
        return None
    if window <= 0 or effective <= 0 or used < 0 or not -5000 <= now_ms-when <= stale_ms:
        return None
    capacity = min(window,effective)
    return {'capacity_tokens':capacity,'occupancy_tokens_at_sample':used,
            'optional_target_bytes':min(MAX_OPTIONAL_TARGET,floor_fraction(capacity,optional_fraction)),
            'capacity_basis':'fresh_exact_task_meter'}


def optional_target(control, raw):
    c,v,r = control.c,control.v,control.r
    ended=getattr(c,'pm65_recovery_accounting_ended',False)
    if getattr(c,'pm65_recovery_internal',False) and not ended:
        return None
    configured, _ = parse(raw, keys=('meter_stale_seconds','post_recovery_optional_fraction'),strict=True)
    seconds = configured['meter_stale_seconds']
    key = v.digest([r[k] for k in ('project_id','store_epoch','host_session_key','agent_id','task_run_id')])
    with c.connection(plane='continuity',maintenance=True) as conn:
        c._assert_continuity(conn)
        if not v.table_exists(conn,'pm65_watch'): return None
        row = conn.execute('SELECT state_json FROM pm65_watch WHERE watch_key=?',(key,)).fetchone()
    if row is None: return None
    state = v.strict_loads(row[0])
    # A public preparation that could not be routed must not reinterpret an
    # unfinished recovery as normal use. The guarded coordinator handles it.
    if (state.get('recovery_due') and not ended) or state.get('episode_pending') or state.get('reset_pending'):
        return None
    return capacity_observation(state,r['context_generation'],c.now(),stale_ms=seconds*1000,
        optional_fraction=configured['post_recovery_optional_fraction'])
