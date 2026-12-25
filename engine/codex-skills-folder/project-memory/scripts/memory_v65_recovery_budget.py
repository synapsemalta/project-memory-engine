# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Pure recovery allowance and exact UTF-8 charging; no host or store access.

Capacity and occupancy are tokens supplied by the verified meter adapter. Output
allowances are bytes, conservatively bounded by the available token allowance.
The guarded recovery ledger must share these charges across every delivered read;
calling this module alone does not establish recovery, identity or authority.
"""
from dataclasses import dataclass
from typing import Optional
from memory_v65_config import DEFAULTS, RECOVERY_KEYS, snapshot, floor_fraction

MAX_RECOVERY_BYTES = 48 * 1024
UNKNOWN_OCCUPANCY_BYTES = 12 * 1024
ASSUMED_CAPACITY_TOKENS = 100000
MIN_WORK_RESERVE_TOKENS = 32000
# 7.8.0: the card may be as long as continuity recovery_card_max_bytes allows (512 to 9,000 bytes, default 2,000);
# before, this cap kept it at 2,000 whatever the setting said. The card still comes out of the same recovery allowance
# (payload_limit), so a longer card leaves less room for the reads after it, and every host prints it whole
# (Claude Code's hook output allows an accounted card up to this size, memory_v65_adapter_claude_code.CARD_MAX_BYTES).
MAX_CARD_BYTES = 9000
CARD_OVERHEAD_BYTES = 200
TOOL_OVERHEAD_BYTES = 600
NO_METER_CORE_BYTES = 8 * 1024
DIAGNOSTIC_MESSAGE = 'Memory read did not provide a complete recovery response. Inspect the exact scope and outcome before retrying.'
DIAGNOSTIC_RETRY = 'inspect_exact_scope_or_stop_automatic_recovery_reads'
# Fixed text for the content-free pending-input control reply. It names the one
# next step, so an agent told to stop on refusals captures instead of stopping.
PENDING_CONTROL_MESSAGE = ('Capture the pending input first: data.pending_input has the exact event IDs, set hash, '
    'revisions and request reference for request_capture (no_request_change with classify_subset when the request '
    'is unchanged). Nothing was read or saved.')
PENDING_CONTROL_RETRY = 'capture_pending_input_then_prepare_context'
# Fixed text of an exhausted allowance's refusal: it names the explicit way forward
# (memory_v65_response_accounting.diagnostic). 7.5.0: the ledger accepts it as an overdraw
# diagnostic too; before, that check raised and the reply said accounting_unavailable.
WAY_OUT_MESSAGE = ('The recovery allowance cannot hold this read; no memory content returned. To continue: call '
                   'recovery_end for this episode (everything already delivered is kept), then prepare_context '
                   'again; that complete preparation finishes recovery.')
WAY_OUT_RETRY = 'recovery_end_then_prepare_context'
# 7.7.0: two more fixed, content-free refusal texts a recovery may deliver (and overdraw for). A read refused because
# input waits for capture names that step; a failed delivery names its closed reason
# (memory_v65_recovery_guard.DELIVERY_FAILURES) instead of only an error class.
CAPTURE_PENDING_MESSAGE = ('Input is waiting for capture, so nothing was read. Read memory_request_status, capture all '
                           'of its pending_event_ids with memory_request_capture, then prepare again.')
CAPTURE_PENDING_RETRY = 'capture_pending_input_then_prepare_context'
DELIVERY_REASONS = {
    'reply_exceeds_room_left': ('The read finished, but its reply did not fit the room left in this recovery, so nothing '
                                'was delivered. If input is waiting, capture it first; otherwise call recovery_end for '
                                'this episode, then prepare_context again.'),
    'reply_exceeds_reserved_room': ('The read finished, but its reply outgrew the room reserved for it, so nothing was '
                                    'delivered. Call recovery_end for this episode, then prepare_context again.'),
    'reply_finalized_twice': ('The read finished, but its reply was handed over twice, so it was withheld. Inspect the '
                              'exact context and ledger before retrying.'),
}
DELIVERY_RETRY = 'follow_the_message_then_retry'


def _integer(value, name, *, optional=False, minimum=0):
    if value is None and optional:
        return
    if type(value) is not int or value < minimum:
        raise ValueError(name + ' must be an integer >= ' + str(minimum) + '.')


@dataclass(frozen=True)
class Allowance:
    capacity_tokens: Optional[int]
    occupancy_tokens: Optional[int]
    reserve_tokens: Optional[int]
    max_bytes: int
    core_only: bool
    basis: str
    meter_available: bool
    policy: Optional[dict] = None


def settings(current=None):
    return (current.policy if current is not None and current.policy is not None else
            {key: DEFAULTS[key] for key in RECOVERY_KEYS})


def card_limit(current):
    # The configured card size (memory_v65_config bounds it to 512-9,000 bytes), never past MAX_CARD_BYTES.
    return min(MAX_CARD_BYTES, settings(current)['recovery_card_max_bytes'])


def allowance(capacity_tokens=None, occupancy_tokens=None, *,
              occupancy_fresh=False, meter_available=False, policy=None):
    """Revision 3 section 8.2, without floating-point rounding or stale samples."""
    _integer(capacity_tokens, 'capacity_tokens', optional=True, minimum=1)
    _integer(occupancy_tokens, 'occupancy_tokens', optional=True)
    if type(occupancy_fresh) is not bool or type(meter_available) is not bool:
        raise ValueError('Meter availability and sample freshness must be booleans.')
    pinned = snapshot(policy)
    configured = pinned or {key: DEFAULTS[key] for key in RECOVERY_KEYS}
    if (meter_available and occupancy_fresh and capacity_tokens is not None
            and occupancy_tokens is not None):
        reserve = max(floor_fraction(capacity_tokens, configured['recovery_reserve_fraction']),
                      configured['recovery_reserve_min_tokens'])
        limit = max(0, min(configured['recovery_allowance_max_bytes'],
                           floor_fraction(capacity_tokens, configured['recovery_capacity_fraction']),
                           capacity_tokens - occupancy_tokens - reserve))
        return Allowance(capacity_tokens, occupancy_tokens, reserve, limit, False,
                         'fresh_occupancy', True, pinned)
    assumed = capacity_tokens if capacity_tokens is not None else configured['recovery_unknown_capacity_tokens']
    limit = min(configured['recovery_allowance_max_bytes'], configured['recovery_unknown_max_bytes'],
                floor_fraction(assumed, configured['recovery_unknown_fraction']))
    # Unknown/stale values do not count as a current occupancy observation.
    return Allowance(capacity_tokens, None, None, limit, True,
                     'occupancy_unknown' if meter_available else 'meter_unavailable', meter_available, pinned)


def no_meter_core_allowance(current):
    """One ledger-controlled fallback, with a shared total ceiling of 8 KiB.

    It is an unverified fit, never a fresh-meter observation. Prior card/tool
    charges remain consumed. The guarded API must record the one-time request;
    calling this function repeatedly cannot increment or reset the allowance.
    """
    if not isinstance(current, Allowance) or current.meter_available:
        raise ValueError('The no-meter fallback requires an unavailable meter.')
    configured = settings(current)
    return Allowance(current.capacity_tokens, None, None,
                     min(configured['recovery_unknown_core_ceiling_bytes'],configured['recovery_allowance_max_bytes']),
                     True, 'unverified_no_meter_core', False, current.policy)


def capped(current, maximum):
    """Keep a prepared/fallback ledger from gaining room after policy changes."""
    _integer(maximum, 'maximum')
    policy = dict(settings(current))
    for key in ('recovery_allowance_max_bytes','recovery_unknown_max_bytes','recovery_unknown_core_ceiling_bytes'):
        policy[key] = min(policy[key], maximum)
    result = allowance(current.capacity_tokens,current.occupancy_tokens,
        occupancy_fresh=current.basis=='fresh_occupancy',meter_available=current.meter_available,policy=policy)
    return no_meter_core_allowance(result) if current.basis=='unverified_no_meter_core' else result


def remaining(current, charged_bytes=0, reserved_bytes=0):
    if not isinstance(current, Allowance):
        raise ValueError('Recovery allowance required.')
    _integer(charged_bytes, 'charged_bytes')
    _integer(reserved_bytes, 'reserved_bytes')
    # A newer smaller capacity can make old charges exceed the new allowance.
    # Never erase history or make fresh room in that case.
    return max(0, current.max_bytes - charged_bytes - reserved_bytes)


def overhead(kind, current=None):
    if kind == 'card':
        return CARD_OVERHEAD_BYTES
    if kind == 'tool':
        return settings(current)['recovery_per_call_overhead_bytes']
    raise ValueError('Delivery kind must be card or tool.')


def payload_limit(current, charged_bytes=0, reserved_bytes=0, *, kind='tool'):
    available = remaining(current, charged_bytes, reserved_bytes)
    limit = max(0, available - overhead(kind, current))
    return min(card_limit(current), limit) if kind == 'card' else limit


def utf8_bytes(serialized):
    """Measure the actual serialized payload, not a dict or character count."""
    if isinstance(serialized, str):
        return serialized.encode('utf-8', errors='strict')
    if isinstance(serialized, bytes):
        serialized.decode('utf-8', errors='strict')
        return serialized
    raise ValueError('Pass the exact serialized UTF-8 response or hook card.')


def delivery_cost(serialized, *, kind='tool', current=None):
    return len(utf8_bytes(serialized)) + overhead(kind, current)


class RecoveryBudgetExceeded(ValueError):
    code = 'RECOVERY_BUDGET_EXCEEDED'

    def __init__(self, *, minimum_required_bytes, remaining_bytes, reason):
        super().__init__('Complete recovery delivery does not fit the remaining allowance.')
        self.minimum_required_bytes = minimum_required_bytes
        self.remaining_bytes = remaining_bytes
        self.reason = reason


def charge(current, charged_bytes, serialized, *, kind='tool', reserved_bytes=0, framing_bytes=None):
    """Return the next aggregate charge or refuse without mutating caller state.

    Every response costs its actual bytes and framing, including an intentional
    redelivery. Idempotent acknowledgement of the same *delivery* belongs to the
    durable ledger; it must not be confused with sending the text a second time.
    """
    raw = utf8_bytes(serialized)
    available = remaining(current, charged_bytes, reserved_bytes)
    framing = overhead(kind,current) if framing_bytes is None else framing_bytes
    _integer(framing, 'framing_bytes', minimum=overhead('card') if kind=='card' else TOOL_OVERHEAD_BYTES)
    cost = len(raw) + framing
    if cost > available or (kind == 'card' and len(raw) > card_limit(current)):
        reason = ('card_limit' if kind == 'card' and len(raw) > card_limit(current) else
                  'limited_space' if current.basis == 'fresh_occupancy' else current.basis)
        raise RecoveryBudgetExceeded(minimum_required_bytes=cost,
                                     remaining_bytes=available, reason=reason)
    return charged_bytes + cost
