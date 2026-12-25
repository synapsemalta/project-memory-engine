# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Admission for a complete required baseline, without changing its contents.

The usual capacity fraction is the target for optional recovery reads. A fresh
required baseline may use the existing absolute ceiling and work reserve. The
same ledger still accounts every delivery; no recovery is ended or restarted.
Only existing allowance-policy fields are persisted, for code-only rollback.
"""
from memory_v65_config import parse
from memory_v65_recovery_budget import allowance,settings,RecoveryBudgetExceeded


def enabled(core):
    raw=core.L.read_config_block(str(core.directory),'continuity')
    # An explicit project fraction was a hard limit before this feature. Keep
    # that intent unless the project explicitly opts into required fitting.
    if 'recovery_capacity_fraction' in raw and 'required_baseline_fit_enabled' not in raw:
        return False
    values,_=parse(raw,keys=('required_baseline_fit_enabled',),strict=True)
    return values['required_baseline_fit_enabled']


def required_allowance(current):
    if current.basis!='fresh_occupancy' or not current.meter_available:
        return current
    policy=dict(settings(current))
    # Capacity/occupancy and the unchanged absolute/work-reserve limits still
    # determine the ceiling. UTF-8 bytes remain a conservative token upper bound.
    policy['recovery_capacity_fraction']=1.0
    policy['recovery_reserve_fraction']=max(0.4,policy['recovery_reserve_fraction'])
    policy['recovery_reserve_min_tokens']=max(32000,policy['recovery_reserve_min_tokens'])
    return allowance(current.capacity_tokens,current.occupancy_tokens,
        occupancy_fresh=True,meter_available=True,policy=policy)


def admit(control,current,operation,*,prepared=False,previous=None):
    if prepared and (previous is None or settings(previous)['recovery_capacity_fraction']!=1.0):
        return current,None
    baseline=(operation=='prepare_context' or
        operation=='memory_changes' and control.r.get('baseline_if_needed') is True)
    if not (baseline or prepared) or not enabled(control.c):
        return current,None
    admitted=required_allowance(current)
    if admitted.max_bytes<=current.max_bytes:
        return current,None
    return admitted,{'mode':'required_baseline' if baseline else 'prepared_recovery_remainder',
        'standard_max_bytes':current.max_bytes,'hard_max_bytes':admitted.max_bytes,
        'basis':'fresh_occupancy_with_work_reserve'}


def fit(current,minimum):
    """Admit only the measured aggregate need, never the whole possible ceiling."""
    maximum=required_allowance(current)
    if type(minimum) is not int or minimum<0:raise ValueError('Invalid required recovery size.')
    if minimum>maximum.max_bytes:
        raise RecoveryBudgetExceeded(minimum_required_bytes=minimum,
            remaining_bytes=maximum.max_bytes,reason='required_baseline_exceeds_hard_ceiling')
    if minimum<=current.max_bytes:return current
    policy=dict(settings(maximum));policy['recovery_allowance_max_bytes']=minimum
    return allowance(maximum.capacity_tokens,maximum.occupancy_tokens,
        occupancy_fresh=True,meter_available=True,policy=policy)
