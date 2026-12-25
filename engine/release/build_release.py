# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Platform layout requirements for scoped 6.2 review artifacts; no installer."""
from pathlib import Path
PLATFORM_REQUIRED_PATHS = {
 'mac-linux': ('AGENTS-SNIPPET-mac-linux.md','DOUBLE-CLICK-ME-TO-SETUP.command',
               'setup_embeddings.sh','codex-skills-folder/project-memory/scripts/setup_embeddings.sh'),
 'windows': ('AGENTS-SNIPPET-windows.md','OPTIONAL-SETUP-LOCAL-SEMANTIC-SEARCH.bat',
             'setup_embeddings.ps1','codex-skills-folder/project-memory/scripts/setup_embeddings.ps1')}
def validate_platform_source(platform, root):
 if platform not in PLATFORM_REQUIRED_PATHS: raise ValueError('Unknown target platform')
 required = PLATFORM_REQUIRED_PATHS[platform] + tuple(
  'codex-skills-folder/project-memory/scripts/' + name for name in ('checkpoint.sh','checkpoint.ps1'))
 for relative in required:
  if not (Path(root)/relative).is_file(): raise ValueError('Missing platform source: '+relative)
