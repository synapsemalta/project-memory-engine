# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Evidence-derived host tiers. Connection or parser success is not a full tier."""
from memory_v65_adapter_base import CAPABILITIES

ASSISTED=('mcp_connection','recall','recovery_package','ai_checkpoint','status')
ASSISTED_RETRIEVAL='assisted_checkpoint_retrieval'
AUTOMATIC=('hook_execution','model_visible_delivery','meter','episodes','recovery','checkpoint_readback')
UNATTENDED=('native_identity','unattended_consolidation')
ALL_CAPABILITIES=tuple(dict.fromkeys((*CAPABILITIES,'toolgap',*ASSISTED,ASSISTED_RETRIEVAL,*AUTOMATIC,*UNATTENDED,'interruption')))


def capability_tier(states,*,identity_exact=None):
    def verified(name):return states.get(name,{}).get('state') in ('qualified','verified_in_use')
    recovery=('recovery_package' if verified('recovery_package') else
              ASSISTED_RETRIEVAL if verified(ASSISTED_RETRIEVAL) else None)
    missing=[name for name in ASSISTED if not verified(name) and not (name=='recovery_package' and recovery)]
    if missing:
        unavailable=states.get('mcp_connection',{}).get('state')=='unavailable'
        return {'highest_verified_tier':0 if unavailable else None,
            'label':'Unavailable' if unavailable else 'Unverified','missing_capabilities':missing,
            'scope':'Only proven operations contribute; other operations may remain individually available.'}
    missing=[name for name in AUTOMATIC if not verified(name)]
    if missing:return {'highest_verified_tier':1,'label':'Assisted','missing_capabilities':missing,
        'assisted_recovery_capability':recovery}
    missing=[name for name in UNATTENDED if not verified(name)]
    if identity_exact is False and 'native_identity' not in missing:missing.append('native_identity')
    if missing:return {'highest_verified_tier':2,'label':'Automatic checkpoints','missing_capabilities':missing}
    return {'highest_verified_tier':3,'label':'Full unattended','missing_capabilities':[]}
