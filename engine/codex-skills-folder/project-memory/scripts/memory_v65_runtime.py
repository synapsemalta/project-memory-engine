# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Admit this exact sibling runtime for API callers loading code by file path.

No store access, host settings or source mutation. A long-lived process with a
different loaded feature implementation must restart instead of mixing releases.
"""
import hashlib
from pathlib import Path
import sys


def prepare(directory):
    directory=Path(directory).resolve()
    for name,module in tuple(sys.modules.items()):
        if not name.startswith('memory_v65_') or module is None:
            continue
        source=getattr(module,'__file__',None)
        target=directory/(name+'.py')
        if not source or not target.is_file():
            raise RuntimeError('Restart the engine: a loaded feature dependency has no matching source.')
        source=Path(source).resolve()
        if source!=target and hashlib.sha256(source.read_bytes()).digest()!=hashlib.sha256(target.read_bytes()).digest():
            raise RuntimeError('Restart the engine: a feature dependency belongs to another release: '+name)
    location=str(directory)
    if not sys.path or sys.path[0]!=location:
        if location in sys.path:sys.path.remove(location)
        sys.path.insert(0,location)
