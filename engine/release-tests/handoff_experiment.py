# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Disposable M3 benchmark capability issuer; not shipped in installed runtime."""
from contextlib import contextmanager
from pathlib import Path
import tempfile


@contextmanager
def experimental_handoff(module, engine, *, plan_id, plan_sha256):
    root = engine.project_root.resolve()
    temporary = Path(tempfile.gettempdir()).resolve()
    if root == temporary or temporary not in root.parents:
        raise ValueError('experimental handoff requires a disposable temporary store')
    if not isinstance(plan_id, str) or not plan_id.strip() or not module._hash(plan_sha256):
        raise ValueError('predeclared experiment plan and digest required')
    previous = getattr(engine, '_handoff_experiment_permit', None)
    permit = module._ExperimentPermit(module._SEAL, engine, module._observe(engine),
                                      plan_id, plan_sha256, engine.now() + 3_600_000)
    engine._handoff_experiment_permit = permit
    try:
        yield permit
    finally:
        permit.active = False
        engine._handoff_experiment_permit = previous
