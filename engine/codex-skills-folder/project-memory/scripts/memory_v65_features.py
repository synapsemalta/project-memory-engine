# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Packaged feature defaults, separate from host capability or write authority.

The retained development source uses opt-ins. The verified 6.5 packaging step
stamps this constant in every runtime copy. No user configuration is rewritten,
no hook is trusted and no host capability is granted by this default policy.
Explicit false or malformed values do not inherit an enabled default. The
existing continuity-wide opt-out also takes precedence over feature defaults.
"""
RELEASE_DEFAULTS_ENABLED = True

DEFAULTS = {
    'v65_scheduler_enabled': True,
    'v65_recovery_enabled': True,
    'v65_consolidation_enabled': True,
    'v65_claude_enabled': True,
    'v65_openclaw_enabled': True,
    'v65_m1_enabled': False,
}


def default_enabled(key):
    return RELEASE_DEFAULTS_ENABLED is True and DEFAULTS.get(key) is True


def feature_enabled(core, key, options=None):
    raw = options if options is not None else core.L.read_config_block(str(core.directory), 'continuity')
    if 'enabled' in raw and not core.L._parse_bool(raw['enabled'], False):
        return False
    return core.L._parse_bool(raw.get(key, default_enabled(key)), False)
