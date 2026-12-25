# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Original 040/064 front door, explicitly bound to the current 6.2 structural contract."""
import importlib.util
from pathlib import Path
spec=importlib.util.spec_from_file_location('scoped_v620_verifier',Path(__file__).with_name('verify_v620.py'))
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
FIXED=module.FIXED
archive_check=module.archive_check
verify_structural=module.verify_structural
