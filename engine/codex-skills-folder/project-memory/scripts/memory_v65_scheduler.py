# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Pure S3 scheduler decisions. No database, host effects, model calls or timers.

The caller serializes observations, supplies actual identity/capture readiness,
and commits state with the stable request ID. Numeric state is provisional.
"""
from __future__ import annotations
import copy
from memory_v65_config import parse, floor_fraction
from memory_v65_adapter_base import AdapterUnavailable,capacity_baseline
from memory_v65_priority import CAPTURE_NUDGES, TOOL_NUDGES

DEFAULTS = {'retry_events': 3, 'retry_ms': 120000, 'max_deliveries': 3,
            'cooldown_ms': 60000, 'toolgap_limit': 5, 'stale_events': 3,
            'stale_ms': 600000, 'stop_enabled': True,
            'meter_allow_provisional': True, 'fallback_verified': False, 'large_output_fraction': 0.25,
            'provisional_meter_trusted': False}
VERIFIED_METER = {'qualified', 'verified_in_use'}


def policy(values=None):
    result = dict(DEFAULTS)
    if values:
        if set(values) - set(result):
            raise ValueError('Unknown scheduler policy.')
        result.update(values)
    for key in ('retry_events', 'retry_ms', 'max_deliveries', 'cooldown_ms',
                'toolgap_limit', 'stale_events', 'stale_ms'):
        low = 0 if key == 'cooldown_ms' else 1
        high = 86400000 if key.endswith('_ms') else 10000000
        if type(result[key]) is not int or not low <= result[key] <= high:
            raise ValueError('Invalid scheduler policy: ' + key)
    if result['max_deliveries'] > 3:
        raise ValueError('S3 allows at most three automatic deliveries.')
    for key in ('stop_enabled', 'meter_allow_provisional', 'fallback_verified', 'provisional_meter_trusted'):
        if type(result[key]) is not bool:
            raise ValueError('Invalid boolean scheduler policy: ' + key)
    result['large_output_fraction'] = parse({'large_output_fraction': result['large_output_fraction']},
        keys=('large_output_fraction',),strict=True)[0]['large_output_fraction']
    return result


def memory_tool(name):
    name = (name or '').lower()
    return any(marker in name for marker in ('project_memory', 'project-memory', 'memory_'))


def _integer(value):
    return type(value) is int and value >= 0


def advance(previous, request, event, meter, capacity, *, now_ms, generation,
            can_checkpoint, input_revision, meter_quality='unverified',
            verified=None, episode_pending=False, request_obsolete=False,
            recovery_anchor=False, priority=None, settings=None, capture_first=False):
    """Return a new state and a request/transition directive; never perform it.

    Event dedupe and compare-and-swap belong to the transaction wrapper.
    An unverified meter can only add early triggers alongside a verified tool-gap
    fallback. Missing fallback evidence is explicit, never silently qualified.
    capture_first (6.6.8 live test G2): no request is captured yet and input waits, so a
    marked message is asked for with action 'capture_first' (capture, then save) instead
    of a checkpoint request, which needs the reference capture returns.
    """
    p = policy(settings)
    if not all(_integer(x) for x in (now_ms, generation, input_revision)):
        raise ValueError('Invalid scheduler clock or revision.')
    if type(can_checkpoint) is not bool or type(episode_pending) is not bool or type(capture_first) is not bool:
        raise ValueError('Readiness must be explicit.')
    name = event.get('event')
    if name not in {'PostToolUse','PostToolBatch','PreModelSwitch','PostModelSwitch','Stop','Interrupt','UserPromptSubmit',
                    'PreCompact','PostCompact','SessionStart'}:
        raise ValueError('Unsupported scheduler event.')
    s = copy.deepcopy(previous)
    s['observed_events'] = s.get('observed_events', 0) + 1
    if s.get('context_generation') != generation:
        for key in ('u_ref', 'sample_sequence', 'awaiting_baseline_after_sequence',
                    'last_sample', 'last_verified_ms', 'last_sample_seen_ms'):
            s.pop(key, None)
        s.update(context_generation=generation, unmetered_bytes=0, tool_gap=0,
                 hooks_since_sample=0)
    turn = event.get('turn_id')
    stopped = list(s.get('continued_turns', []))
    interrupted = list(s.get('interrupted_turns', []))
    if turn and name in {'UserPromptSubmit','PostToolUse','PostToolBatch'} and turn != s.get('turn_id'):
        s.update(turn_id=turn, turn_input_revision=input_revision)
    if name == 'Interrupt' and turn and turn not in interrupted:
        interrupted.append(turn)
    s['interrupted_turns'] = interrupted[-64:]
    s['last_hook_ms'] = now_ms
    s['last_hook_event'] = name
    is_tool = name in {'PostToolUse','PostToolBatch'}
    tool_count=event.get('tool_count',1)
    if not _integer(tool_count) or tool_count>128:raise ValueError('Invalid effective tool count.')
    is_memory = is_tool and memory_tool(event.get('tool_name'))
    normal_tool = is_tool and not is_memory
    if is_tool:
        s['observed_tool_events'] = s.get('observed_tool_events', 0) + tool_count

    sample = meter.get('sample') if meter.get('available') else None
    # Persist the explained capacity across generations and reader rebases.
    # A reader starting at a transcript tail may not have seen the prior model.
    # Invalid usage cannot erase this baseline or inflate the saved interval.
    # 7.3.0: a Claude Code transcript reading carries no window when nothing reported one (the
    # desktop app has no status line); it explains no capacity, so the last explained pair stays.
    windowed = lambda x: x if x is None or x.get('window_tokens') is not None else None   # noqa: E731
    try:
        baseline=capacity_baseline(None,s.get('capacity_baseline'))
        if baseline is None:baseline=capacity_baseline(windowed(previous.get('last_sample')))
        s['capacity_baseline']=capacity_baseline(windowed(sample),baseline)
    except AdapterUnavailable as error:
        sample=None
        meter={**meter,'available':False,'fresh':False,'sample':None,'reason':error.reason}
        capacity={'available':False}
    if sample and not (_integer(sample.get('used_tokens')) and
                       _integer(sample.get('sequence')) and
                       _integer(sample.get('timestamp_ms'))):
        raise ValueError('Invalid normalized meter sample.')
    sequence = sample['sequence'] if sample else None
    new_sample = sample is not None and sequence != s.get('sample_sequence')
    if new_sample:
        s.update(sample_sequence=sequence, last_sample=copy.deepcopy(sample),
                 hooks_since_sample=0, unmetered_bytes=0, last_sample_seen_ms=now_ms)
    elif is_tool:
        s['hooks_since_sample'] = s.get('hooks_since_sample', 0) + tool_count
    fresh = bool(sample and meter.get('fresh') and
                 s.get('hooks_since_sample', 0) < p['stale_events'] and
                 now_ms - sample['timestamp_ms'] <= p['stale_ms'])
    # Retain no stale numeric value after an explicit parser/meaning failure.
    used = sample['used_tokens'] if sample else None
    s['meter_available'], s['meter_fresh'] = sample is not None, fresh
    s['meter_reason'] = meter.get('reason')
    s['meter_quality'] = meter_quality
    if verified:
        s['last_verified'] = copy.deepcopy(verified)
        s['last_verified_ms'] = now_ms
        if new_sample and fresh:
            # 6.6.8: the sample that arrived with the save's own tool event already holds the
            # saved state, so growth after it is new work. Waiting for the next sample (as
            # before) silently dropped everything that sample added (up to a whole long reply
            # or a pasted document) from the next checkpoint's count.
            s['u_ref'] = used
            s.pop('awaiting_baseline_after_sequence', None)
        else:
            s['awaiting_baseline_after_sequence'] = sequence if sequence is not None else -1
        s.update(unmetered_bytes=0, tool_gap=0)
    waiting = s.get('awaiting_baseline_after_sequence')
    if not verified and fresh and waiting is not None and sequence > waiting:
        s['u_ref'] = used
        s.pop('awaiting_baseline_after_sequence', None)
    if fresh and 'u_ref' not in s:
        s['u_ref'] = used

    if normal_tool and not verified:
        byte_count = event.get('tool_response_bytes', 0)
        if not _integer(byte_count):
            raise ValueError('Invalid tool byte count.')
        s['unmetered_bytes'] = min(2**53, s.get('unmetered_bytes', 0) + byte_count)
        s['tool_gap'] = s.get('tool_gap', 0) + tool_count
    else:
        byte_count = 0
    interval = capacity.get('interval_tokens') if capacity.get('available') else None
    effective = capacity.get('effective_capacity_tokens') if capacity.get('available') else None
    # 7.3.0: an unknown window (window_known False) has a checkpoint step but no room to report
    window_unknown = capacity.get('window_known') is False and effective is None
    if interval is not None and (not _integer(interval) or interval == 0 or not (_integer(effective) or window_unknown)):
        raise ValueError('Invalid normalized capacity.')
    prior_capacity = s.get('effective_capacity_tokens')
    capacity_drop = bool(used is not None and effective is not None and used >= effective and
                         (prior_capacity is None or effective < prior_capacity))
    if interval is not None and window_unknown:
        s.update(interval_tokens=interval, capacity=copy.deepcopy(capacity))
        s.pop('effective_capacity_tokens', None); s.pop('context_capacity_tokens', None)
    elif interval is not None:
        context = capacity.get('context_capacity_tokens')
        s.update(interval_tokens=interval, effective_capacity_tokens=effective,
                 # 6.7.1: recovery and context sizing read the real room, never the checkpoint cap.
                 context_capacity_tokens=context if _integer(context) and context > 0 else effective,
                 capacity=copy.deepcopy(capacity))
    observed_growth = max(0, used - s.get('u_ref', used)) if used is not None else None
    effective_growth = (observed_growth + (0 if fresh else s.get('unmetered_bytes', 0))
                        if observed_growth is not None else None)
    numeric_baseline_ready = 'awaiting_baseline_after_sequence' not in s
    meter_usable = bool(numeric_baseline_ready and sample and interval and
                        (meter_quality in VERIFIED_METER or
                         (meter_quality in {'unknown','unverified','reverify_required'} and
                          p['meter_allow_provisional'] and p['fallback_verified'])))
    # 7.3.0: a host whose own in-use check trusts its provisional meter (Claude Code) asks by growth
    # while that meter is usable, and by the tool gap only without one
    fallback = p['fallback_verified'] and (not meter_usable or (meter_quality not in VERIFIED_METER and
                                                                not p['provisional_meter_trusted']))
    reason = None
    if meter_usable and (effective_growth >= interval or capacity_drop):
        reason = 'capacity_drop' if capacity_drop else 'numeric_growth' if fresh else 'stale_meter_byte_upper_bound'
    elif meter_usable and byte_count >= floor_fraction(interval,p['large_output_fraction']) and effective_growth >= interval // 2:
        reason = 'large_output'
    fallback_due = fallback and s.get('tool_gap', 0) >= p['toolgap_limit']
    if fallback_due:
        reason = reason or ('meter_baseline_pending_toolgap' if sample and not numeric_baseline_ready else
                            'meter_unavailable_toolgap' if not meter_usable else 'provisional_meter_toolgap')
    if not sample and not p['fallback_verified']:
        s['meter_reason'] = s['meter_reason'] or 'meter_unavailable_fallback_unverified'
    if priority is not None and not (type(priority) is dict and _integer(priority.get('input_revision'))
                                     and isinstance(priority.get('marker_id'), str)):
        raise ValueError('Invalid priority marker.')
    if recovery_anchor:
        reason = 'post_recovery_anchor'
    elif priority:
        # 6.6.8 (F62): the person's own importance cue (or a steer); no growth, cooldown or
        # baseline gate applies. The recovery anchor still comes first.
        reason = 'priority_cue'
    s.update(observed_growth_tokens=observed_growth, growth_upper_bound_tokens=effective_growth,
             waiting_for_capture=not can_checkpoint, fallback_active=fallback,
             fallback_verified=p['fallback_verified'])
    if interval and used is not None:
        s['band_from'], s['band_to'] = s.get('u_ref', used) // interval, used // interval

    fulfilled = bool(verified and request and verified.get('checkpoint_request_id') == request['request_id'])
    # 6.6.8: an exhausted (overdue) request is overtaken by any other verified checkpoint.
    # Before, it stayed open forever and no later automatic request could ever be made for
    # this chat. A request still being delivered stays open for its own exact save.
    covered = bool(verified and request and not fulfilled and request.get('state') == 'overdue')
    transition = 'verified' if fulfilled else 'overtaken' if (request_obsolete or covered) else None
    active_request = request if request and not (fulfilled or request_obsolete or covered) else None
    delivery = copy.deepcopy(s.get('delivery', {}))
    if active_request and delivery.get('request_id') != active_request['request_id']:
        # Upgrading an open M1 request preserves its effect and starts from the
        # one delivery that M1 already made. It never resets to zero attempts.
        delivery = {'request_id': active_request['request_id'], 'attempts': 1,
                    'last_event': s['observed_events'], 'last_ms': active_request['updated_ms']}
    eligible = bool(can_checkpoint and not episode_pending and name not in {'Interrupt','PreModelSwitch'} and
                    (numeric_baseline_ready or fallback_due or bool(priority)) and not verified)
    if s.get('last_verified_ms') is not None and not recovery_anchor and not priority:
        elapsed = now_ms - s['last_verified_ms']
        growth_ok = effective_growth is not None and interval is not None and effective_growth >= interval // 2
        if fallback and s.get('tool_gap', 0) >= p['toolgap_limit']:
            growth_ok = True
        eligible = eligible and elapsed >= p['cooldown_ms'] and growth_ok

    action, continue_turn = None, False
    if active_request and active_request['state'] == 'saved':
        eligible = False  # A failed readback must not issue another save.
    # 6.6.8: a turn whose input changed after its first tool event (a steer captured
    # mid-turn, or the agent capturing after reading files first) can still end in one
    # continuation; the request text says to capture any pending input first. A turn that
    # only answered (no tool event set s['turn_id']) continues only for its priority marker.
    marked_turn = bool(priority and turn and priority.get('turn_id') == turn)
    stop_allowed = (name == 'Stop' and p['stop_enabled'] and bool(turn) and
                    (s.get('turn_id') == turn or marked_turn) and
                    event.get('stop_hook_active') is False and turn not in stopped and
                    turn not in interrupted)
    if name == 'Stop' and active_request and (not stop_allowed or not eligible):
        if turn in stopped:
            transition = 'overdue'
    if (priority and active_request and eligible and delivery.get('attempts', 0) >= p['max_deliveries']
            and (is_tool or stop_allowed)):
        # 6.6.8 (F62): an exhausted older request cannot stand in for the marked message; it
        # is overtaken and the marked message gets its own, separately bounded request.
        transition, active_request = 'overtaken', None
    if active_request and eligible and delivery['attempts'] < p['max_deliveries']:
        retry_due = (s['observed_events'] - delivery['last_event'] >= p['retry_events'] and
                     now_ms - delivery['last_ms'] >= p['retry_ms'])
        # 6.6.8 (F62): an open request is re-sent at once, one time per marker (cap kept).
        pushed = bool(priority and delivery.get('priority_marker') != priority['marker_id'])
        if stop_allowed or (is_tool and (retry_due or pushed)):
            action = 'redeliver'
            continue_turn = stop_allowed
            delivery.update(attempts=delivery['attempts'] + 1, last_event=s['observed_events'], last_ms=now_ms)
            if priority:
                delivery['priority_marker'] = priority['marker_id']
            if delivery['attempts'] >= p['max_deliveries']:
                transition = 'overdue'
    elif active_request and delivery.get('attempts', 0) >= p['max_deliveries']:
        transition = 'overdue'
    # 6.7.0 (G3): after a capture-first nudge the agent's next calls are memory tools (status,
    # capture); the checkpoint request is sent at the first of them that sees the capture.
    nudge = s.get('capture_nudge') if isinstance(s.get('capture_nudge'), dict) else None
    if nudge and nudge.get('awaiting') and verified:
        nudge['awaiting'] = False
    capture_followup = bool(nudge and nudge.get('awaiting'))
    if not active_request and reason and eligible and (normal_tool or stop_allowed or name=='PostModelSwitch' or
                                                        (is_tool and (recovery_anchor or bool(priority) or
                                                                      capture_followup))):
        action = 'request'
        continue_turn = stop_allowed
        delivery = {'request_id': None, 'attempts': 1,
                    'last_event': s['observed_events'], 'last_ms': now_ms}
        if priority:
            delivery['priority_marker'] = priority['marker_id']
        if nudge:
            nudge['awaiting'] = False
    if (action is None and priority and capture_first and not can_checkpoint and not episode_pending
            and name not in {'Interrupt', 'PreModelSwitch'} and (is_tool or stop_allowed)
            and int(priority.get('nudges') or 0) < (CAPTURE_NUDGES if stop_allowed else TOOL_NUDGES)):
        # 6.6.8 (G2): a marked message must not wait for the agent to capture on its own.
        action, reason = 'capture_first', 'priority_cue'
        continue_turn = stop_allowed
    if (action is None and capture_first and not can_checkpoint and not priority and not recovery_anchor
            and not episode_pending and reason and name not in {'Interrupt', 'PreModelSwitch'}
            and (numeric_baseline_ready or fallback_due) and not verified and (normal_tool or stop_allowed)):
        # 6.7.0 (G3, live test): ordinary work grew past the interval while nothing is captured
        # (a model that never captures by itself). The checkpoint request needs a captured
        # request, so ask for the capture first, at most CAPTURE_NUDGES times per input revision,
        # with the same cooldown and growth gate as a request.
        gate = True
        if s.get('last_verified_ms') is not None:
            growth_ok = effective_growth is not None and interval is not None and effective_growth >= interval // 2
            if fallback and s.get('tool_gap', 0) >= p['toolgap_limit']:
                growth_ok = True
            gate = now_ms - s['last_verified_ms'] >= p['cooldown_ms'] and growth_ok
        nudged = s.get('capture_nudge') if isinstance(s.get('capture_nudge'), dict) else {}
        count = nudged.get('count', 0) if nudged.get('input_revision') == input_revision else 0
        if gate and count < (CAPTURE_NUDGES if stop_allowed else TOOL_NUDGES):   # 6.7.1 (B1)
            action = 'capture_first'
            continue_turn = stop_allowed
            s['capture_nudge'] = {'input_revision': input_revision, 'count': count + 1, 'awaiting': True}
    if continue_turn:
        stopped.append(turn)
    s['continued_turns'] = stopped[-64:]
    s['delivery'] = delivery
    return {'state': s, 'action': action, 'transition': transition,
            'trigger_reason': reason, 'continue_turn': continue_turn,
            'automatic_checkpointing_qualified': False}

