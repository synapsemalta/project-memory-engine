# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Code-only adapter maintenance; preview by default, never grants host trust."""
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parent/'codex-skills-folder/project-memory/scripts'))
from pm_adapter_setup import main
if __name__=='__main__':raise SystemExit(main())
