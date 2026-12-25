# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Existing fault probes adapted to owned-stage publication; product source unchanged."""
import contextlib
from unittest import mock

@contextlib.contextmanager
def publication_fault(core, target, landed, exception, fired):
    previous = core.fault_hook
    boundary = 'offline_after_replace' if landed else 'offline_before_replace'
    def inject(name, engine, details):
        if name == boundary and details['original_path'] == str(target) and not fired:
            fired.append(True)
            raise exception()
        if previous is not None:
            previous(name, engine, details)
    core.fault_hook = inject
    try:
        yield
    finally:
        core.fault_hook = previous


def _raises(side_effect):
    return isinstance(side_effect, BaseException) or (isinstance(side_effect, type) and issubclass(side_effect, BaseException))


@contextlib.contextmanager
def copy_publication(core, side_effect):
    """7.0.2: older probes patched legacy._streamed_atomic_copy to lose a save's acknowledgement. Offline-copy
    saves no longer use that copy (they publish through the owned working stage; the copy now makes only the .bak
    backup), so those probes stopped reaching the save. The probe now runs where the stage is about to replace a
    store, as side_effect(staged store, store): calling the real copy there lands the new store, and raising
    there loses the acknowledgement, which is what each probe simulated. An exception given as the side effect
    (as with mock) is raised there, for the checks that a call publishes nothing. Assertions are unchanged."""
    previous = core.fault_hook

    def inject(name, engine, details):
        if previous is not None:
            previous(name, engine, details)
        if name == 'offline_before_replace':
            if _raises(side_effect):
                raise side_effect
            side_effect(details['stage_path'], details['original_path'])

    core.fault_hook = inject
    try:
        yield
    finally:
        core.fault_hook = previous


def publication_patch(core, owner, name, function):
    """For the loops that patch MemoryConnection.commit (local-direct, unchanged) or
    legacy._streamed_atomic_copy (offline-copy, now copy_publication)."""
    if name == '_streamed_atomic_copy':
        return copy_publication(core, function)
    return mock.patch.object(owner, name, new=function)
