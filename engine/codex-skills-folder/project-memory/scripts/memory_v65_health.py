# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""In-memory MCP liveness observations independent of the hooks they inspect.

No disk writes or background work. Completed calls are counted separately from
in-flight calls; a reconnect starts a new observation window and reports it.
"""
from __future__ import annotations
import threading
import time

# A call's own PostToolUse hook runs after the host receives its result, and
# Codex often sends several memory calls at once. A completed call therefore
# counts as hook-silent only once this long has passed without a new hook
# (LIVE-TEST-6: batched calls reported hooks_not_observed while hooks ran).
SETTLE_SECONDS = 10.0
MAX_TRACKED_FINISHES = 1024


class HookActivityMonitor:
    def __init__(self, threshold=2, maximum_sessions=256, settle_seconds=SETTLE_SECONDS, clock=time.monotonic):
        if type(threshold) is not int or threshold < 2:
            raise ValueError('Hook silence needs at least two completed calls.')
        if type(maximum_sessions) is not int or maximum_sessions < 1:
            raise ValueError('Monitor session bound must be positive.')
        if type(settle_seconds) not in (int, float) or not 0 <= settle_seconds <= 3600:
            raise ValueError('Hook settle time must be 0 through 3600 seconds.')
        self.threshold, self.maximum_sessions = threshold, maximum_sessions
        self.settle_seconds, self.clock = settle_seconds, clock
        self._sessions, self._lock = {}, threading.RLock()

    def _session(self, key, hook_marker):
        if key not in self._sessions:
            if len(self._sessions) >= self.maximum_sessions:
                idle = next((k for k, v in self._sessions.items() if not v['inflight']), None)
                if idle is None:
                    return None
                del self._sessions[idle]
            self._sessions[key] = {'completed': 0, 'total_completed': 0, 'inflight': 0,
                'hook_marker': hook_marker, 'finished': [], 'last_activity': time.monotonic()}
        state = self._sessions[key]
        if hook_marker != state['hook_marker']:
            state.update(hook_marker=hook_marker, completed=0, finished=[])
        return state

    def _finished(self, state):
        state['finished'].append(self.clock())
        del state['finished'][:-MAX_TRACKED_FINISHES]

    def begin(self, key, hook_marker):
        with self._lock:
            state = self._session(key, hook_marker)
            if state is not None:
                state['inflight'] += 1
            return state is not None

    def finish(self, key, hook_marker):
        with self._lock:
            state = self._session(key, hook_marker)
            if state is not None:
                state['inflight'] = max(0, state['inflight'] - 1)
                state['completed'] += 1
                state['total_completed'] += 1
                state['last_activity'] = time.monotonic()
                self._finished(state)

    def complete(self,key):
        """Count completion without reapplying a potentially old hook marker."""
        with self._lock:
            state=self._sessions.get(key)
            if state is not None:
                state['inflight']=max(0,state['inflight']-1)
                state['completed']+=1
                state['total_completed']+=1
                state['last_activity']=time.monotonic()
                self._finished(state)

    def inspect(self, key, hook_marker, *, identity_exact, hooks_present,
                last_hook_ms=None, previous_fingerprint=None, current_fingerprint=None, threshold=None):
        selected_threshold=self.threshold if threshold is None else threshold
        if type(selected_threshold) is not int or not 2 <= selected_threshold <= 1000:
            raise ValueError('Hook silence threshold must be 2 through 1000 calls.')
        with self._lock:
            state = self._session(key, hook_marker)
            if state is None:
                return {'state': 'unknown', 'reason': 'monitor_capacity_exhausted'}
            count, inflight, total = state['completed'], state['inflight'], state['total_completed']
            now = self.clock()
            # Only calls whose own hook had time to arrive can show silence.
            settled = sum(1 for at in state['finished'] if now - at >= self.settle_seconds)
        changed = bool(previous_fingerprint and current_fingerprint and
                       previous_fingerprint != current_fingerprint)
        if hooks_present is False:
            status, reason = 'unavailable', 'required_hook_entries_missing'
        elif inflight:
            status, reason = 'unknown', 'calls_in_flight'
        elif settled >= selected_threshold:
            status = 'unavailable'
            reason = 'hooks_not_observed' if identity_exact else 'hooks_not_observed_unconfirmed'
        elif changed:
            status, reason = 'reverify_required', 'integration_fingerprint_changed'
        elif count == 0:
            status, reason = 'unknown', 'idle_not_checked'
        else:
            status, reason = 'unverified', 'observed_activity_not_full_delivery_qualification'
        return {'state': status, 'reason': reason, 'completed_calls_since_hook': count,
                'settled_calls_since_hook': settled, 'hook_settle_seconds': self.settle_seconds,
                'server_completed_calls':total,
                'inflight_calls': inflight, 'last_hook_ms': last_hook_ms,
                'hook_silence_threshold':selected_threshold,'fingerprint_changed': changed, 'native_host_qualified': False,
                'trust_action': ('Review project hook entries and re-approve changed hooks in the host if requested.'
                                 if status == 'unavailable' else None),
                'preserved_capabilities': ['recall', 'status', 'AI-initiated checkpoint when identity is valid'],
                'scope': 'This server process only; reconnect resets counts. No calls means idle, not failure.'}

