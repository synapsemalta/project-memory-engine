# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Pure, bounded public continuity settings. No file, store or host access.

Defaults are optional at read time. Existing configuration files are never
rewritten to add these controls. Runtime callers validate only their own keys.
"""
from decimal import Decimal, InvalidOperation
from fractions import Fraction


SPECS = {
    'checkpoint_interval_divisor': (5, 'int', 3, 10),
    'checkpoint_interval_min_tokens': (8000, 'int', 1, 10000000),
    'checkpoint_capacity_tokens': (0, 'int', 0, 10000000),
    'checkpoint_target_bytes': (6144, 'int', 1024, 65536),
    'checkpoint_request_max_attempts': (3, 'int', 1, 3),
    'checkpoint_request_retry_events': (3, 'int', 1, 1000),
    'checkpoint_request_retry_seconds': (120, 'int', 1, 86400),
    'checkpoint_request_cooldown_seconds': (60, 'int', 0, 86400),
    'large_output_fraction': (0.25, 'fraction', 0, 1),
    'meter_stale_events': (3, 'int', 1, 1000),
    'meter_stale_seconds': (600, 'int', 1, 86400),
    'stop_continuation_enabled': (True, 'bool', None, None),
    'automatic_binding_enabled': (True, 'bool', None, None),
    # 6.6.0: Codex helper chats name a transcript that never exists; they get no task.
    'automatic_binding_requires_transcript': (True, 'bool', None, None),
    # 6.6.0: empty automatic task shells idle this long are closed (0 = never).
    'automatic_run_idle_hours': (24, 'int', 0, 8760),
    # 6.6.7 (F42): task runs a chat opened itself (every chat before 6.6), never bound to a
    # request, idle this many days are closed so their waiting deliveries settle (0 = never).
    'manual_run_idle_days': (14, 'int', 0, 3650),
    # 6.6.0: a recovery with no AI recovery read this long stops pausing bookmarks (0 = never).
    # Deliberately not named recovery_*: those keys form the recovery allowance policy.
    'stalled_recovery_timeout_minutes': (120, 'int', 0, 10080),
    # 6.6.0: during a recovery, pure status reads are capped so they cannot spend
    # the memory-content allowance (bytes; recovery and request reads are not capped).
    'status_read_max_bytes_during_recovery': (4096, 'int', 4096, 65536),
    # 6.6.0: search also shows labelled tiers (0 switches a tier off).
    'search_notes_max_items': (5, 'int', 0, 20),
    'search_past_requests_max_items': (5, 'int', 0, 20),
    # 7.2: every checkpoint is searchable in full, by words and by meaning,
    # from its own index (runtime/checkpoint-index.sqlite) that the background chores fill. Search shows
    # up to this many of its matches as history after the saved knowledge (0 switches the tier off);
    # false stops filling the index too. 8.3.0: 14 instead of 6. A question asked in other words often finds its text
    # between the sixth and the fourteenth place, and these texts are short (half of them under 160 characters).
    'search_history_max_items': (14, 'int', 0, 20),
    'checkpoint_search_enabled': (True, 'bool', None, None),
    'meter_allow_provisional': (True, 'bool', None, None),
    # 6.6.8 (F62): a message with an importance cue ("this is important", a decision, a
    # milestone) or sent while the agent is still working (a steer) gets its own checkpoint
    # at once, even right after another one; at most this many per hour (0 = no limit).
    'priority_checkpoint_enabled': (True, 'bool', None, None),
    'priority_checkpoint_max_per_hour': (6, 'int', 0, 60),
    'recovery_card_max_bytes': (2000, 'int', 512, 9000),
    'recovery_capacity_fraction': (0.06, 'fraction', 0, 1),
    'required_baseline_fit_enabled': (True, 'bool', None, None),
    'recovery_allowance_max_bytes': (49152, 'int', 0, 49152),
    'recovery_reserve_fraction': (0.4, 'fraction', 0, 1),
    'recovery_reserve_min_tokens': (32000, 'int', 0, 10000000),
    'recovery_unknown_max_bytes': (12288, 'int', 0, 12288),
    'recovery_unknown_fraction': (0.03, 'fraction', 0, 1),
    'recovery_unknown_capacity_tokens': (100000, 'int', 1, 10000000),
    'recovery_unknown_core_ceiling_bytes': (8192, 'int', 0, 8192),
    'recovery_per_call_overhead_bytes': (600, 'int', 600, 65536),
    'post_recovery_optional_fraction': (0.05, 'fraction', 0, 1),
    'consolidation_min_checkpoints': (3, 'int', 1, 32),
    'consolidation_max_items_per_pass': (30, 'int', 1, 128),
    'consolidation_max_batches_per_pass': (3, 'int', 1, 3),
    'health_hook_silence_calls': (2, 'int', 2, 1000),
    'health_delivery_failures': (3, 'int', 1, 3),
    # 6.6.0: due INDEX/continuity jobs run after calls that save something.
    'housekeeping_max_jobs': (5, 'int', 0, 50),
    'housekeeping_deadline_ms': (1000, 'int', 100, 5000),
    # 6.6.8 (F49): the store-wide tidy-up after saves runs at most once per this many minutes
    # per store (0 = after every save).
    'housekeeping_sweep_minutes': (10, 'int', 0, 1440),
    # 6.6.8 (F61): waiting jobs of quiet chats (INDEX, continuity, search vectors) and the
    # tidy-up also run by themselves, in a short low-priority process started after hooks and
    # tool calls, at most once per this many seconds while work is left (false = never).
    'background_chores_enabled': (True, 'bool', None, None),
    'background_interval_seconds': (120, 'int', 30, 3600),
    # 6.6.6: request_complete first runs its sources' due follow-up jobs for up to this
    # long, then its own INDEX/continuity jobs for up to 10 s (0 = never).
    'completion_follow_up_seconds': (20, 'int', 0, 25),
    # 7.0: catch-up size, the most a prepare_context or resume_task reply may give its must-haves
    # (always-applies rules and the current request) past the budget sent. The person sets it in
    # the control panel; it can only be lowered from the 6.7.4 ceiling of 262,144 bytes.
    'catch_up_max_bytes': (262144, 'int', 65536, 262144),
    # 8.0.0: the checked copy of each store file (memory.sqlite.bak, continuity.sqlite.bak) is renewed before the
    # first change after this many hours, not before every change (0 = before every change, as before 8.0.0).
    'store_backup_interval_hours': (24, 'int', 0, 8760),
    # 8.0.0: with every message of the person, the prompt hook looks this project's memory up with the message's own
    # words and hands the chat the few best matches, inside this many bytes (false = never; memory_v80_recall).
    'recall_on_message_enabled': (True, 'bool', None, None),
    'recall_on_message_max_bytes': (2000, 'int', 512, 4000),
    # 8.0.0: the project's own copy of its chats (memory_v80_chat_copy): the person's messages and the AI's final
    # replies, from the hooks. Off until the person has been asked for this project. At the cap the oldest wording
    # goes first; saved memories are never touched by it.
    'chat_copy_enabled': (False, 'bool', None, None),
    'chat_copy_max_mb': (500, 'int', 1, 4096),
    # True once the person has answered the question for this project (yes or no), so it is put only once.
    'chat_copy_asked': (False, 'bool', None, None),
    # A search shows up to this many matches from the chat copy, after everything else, in the room that is left
    # (0 switches the tier off).
    'search_chat_max_items': (4, 'int', 0, 20),
}
DEFAULTS = {key: spec[0] for key, spec in SPECS.items()}
RECOVERY_KEYS = tuple(k for k in SPECS if k.startswith('recovery_'))


class InvalidConfiguration(ValueError):
    code = 'INVALID_CONTINUITY_CONFIG'

    def __init__(self, keys):
        self.keys = tuple(sorted(keys))
        super().__init__('Invalid continuity controls: ' + ', '.join(self.keys))


def _value(value, spec):
    _, kind, low, high = spec
    if kind == 'bool':
        if type(value) is bool: return value
        if type(value) in (str, int):
            text = str(value).strip().lower()
            if text in ('true', 'yes', 'on', '1'): return True
            if text in ('false', 'no', 'off', '0'): return False
        raise ValueError('Expected a boolean.')
    if kind == 'int':
        if type(value) is str and len(value) <= 16 and value.isascii() and value.isdecimal():
            value = int(value)
        if type(value) is not int or not low <= value <= high:
            raise ValueError('Integer outside its supported range.')
        return value
    if type(value) not in (int, float, str) or len(str(value)) > 64:
        raise ValueError('Expected a bounded decimal fraction.')
    try:
        number = Decimal(str(value))
        if not number.is_finite() or not Decimal(str(low)) <= number <= Decimal(str(high)):
            raise ValueError('Fraction outside its supported range.')
        normalized = float(number)
        if number != 0 and normalized == 0:
            raise ValueError('Fraction is too small to represent.')
        return normalized
    except InvalidOperation as error:
        raise ValueError('Expected a decimal fraction.') from error


def parse(raw, *, keys=None, strict=False):
    if type(raw) is not dict: raise ValueError('Configuration must be an object.')
    selected = tuple(SPECS if keys is None else keys)
    if set(selected) - set(SPECS): raise ValueError('Unknown configuration keys.')
    values, invalid = {}, []
    for key in selected:
        try: values[key] = _value(raw.get(key, DEFAULTS[key]), SPECS[key])
        except (TypeError, ValueError, OverflowError):
            invalid.append(key)
            # An invalid side-effect switch cannot enable task creation or Stop.
            values[key] = False if SPECS[key][1] == 'bool' else DEFAULTS[key]
    if strict and invalid: raise InvalidConfiguration(invalid)
    return values, invalid


def snapshot(values=None):
    """Canonical recovery policy; None retains the original default row format."""
    if values is None: return None
    if type(values) is not dict or set(values) - set(RECOVERY_KEYS):
        raise ValueError('Unexpected recovery policy field.')
    normalized, _ = parse(values, keys=RECOVERY_KEYS, strict=True)
    return None if normalized == {k: DEFAULTS[k] for k in RECOVERY_KEYS} else normalized


def recovery(core):
    raw = core.L.read_config_block(str(core.directory), 'continuity')
    values, _ = parse(raw, keys=RECOVERY_KEYS, strict=True)
    return snapshot(values)


def floor_fraction(amount, fraction):
    value = Fraction(str(fraction))
    return amount * value.numerator // value.denominator
