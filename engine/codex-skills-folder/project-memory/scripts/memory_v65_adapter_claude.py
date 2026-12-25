# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Compatibility import for the S7.1 development module name."""
from memory_v65_adapter_claude_code import (ADAPTER_VERSION,MAX_INPUT_BYTES,EVENTS,TOKEN_FIELDS,
    normalise_statusline,normalise_hook,hook_context,format_result,read_meter,probe,main,
    _snapshot,_object,_path,_prompt,_percent)

if __name__=='__main__':raise SystemExit(main())
