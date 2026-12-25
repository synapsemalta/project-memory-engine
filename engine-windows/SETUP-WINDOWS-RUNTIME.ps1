# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
param([string]$Python = 'python')
$ErrorActionPreference = 'Stop'
if ($env:OS -ne 'Windows_NT') { throw 'This setup is for Windows only.' }
# Install only the pinned runtime data dependency. No store is opened or migrated.
& $Python -m pip install --disable-pip-version-check --only-binary=:all: --require-hashes --no-deps -r (Join-Path $PSScriptRoot 'requirements-windows.txt')
if ($LASTEXITCODE -ne 0) { throw 'Windows timezone-data installation failed.' }
Write-Host 'Windows timezone data installed for the selected Python interpreter.'
