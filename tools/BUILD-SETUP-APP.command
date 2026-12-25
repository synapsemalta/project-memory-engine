#!/bin/zsh
# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
#
# Builds "Project Memory Setup.app" on this Mac from the application folder next to this file. It works in a private
# build environment in ~/Library/Caches and changes no project, no setting and nothing that is installed.
set -eu
set -o pipefail
DIR="$(cd -- "$(dirname -- "$0")" && pwd)"
APP="$DIR/application"
VENV="$HOME/Library/Caches/ProjectMemoryBuild/venv-py313"
[ -f "$APP/APPLICATION-CANDIDATE.json" ] || { echo "The folder \"application\" is not next to this file."; exit 1; }
if [ "$(uname -m)" != arm64 ]; then echo "This builds the app for Macs with Apple silicon (M1 or newer)."; exit 1; fi
if [ ! -x "$VENV/bin/python" ]; then
  # Python 3.13: the private one of an installed Project Memory, or one installed on this Mac.
  BASEPY=""
  for candidate in "$HOME/Library/Application Support/Project Memory/releases/"*/python/bin/python3(Nn) \
      /Library/Frameworks/Python.framework/Versions/3.13/bin/python3 /opt/homebrew/bin/python3.13 "$(command -v python3.13 || true)"; do
    if [ -n "$candidate" ] && [ -x "$candidate" ] && "$candidate" -c 'import sys; raise SystemExit(sys.version_info[:2] != (3, 13))' 2>/dev/null; then BASEPY="$candidate"; fi
  done
  if [ -z "$BASEPY" ]; then
    echo "Building needs Python 3.13. Install it from https://www.python.org/downloads/macos/ and double-click this file again."; exit 1
  fi
  echo "Creating the build environment (one time)..."
  "$BASEPY" -m venv "$VENV"
fi
echo "Getting the build tools (PySide6, PyInstaller)..."
"$VENV/bin/python" -m pip install --quiet --upgrade pip
"$VENV/bin/python" -m pip install --quiet -r "$APP/requirements-build.txt"
cd "$APP"
export MEMORY_DIRECT_IO=1 PYTHONDONTWRITEBYTECODE=1 QT_QPA_PLATFORM=offscreen
export PYINSTALLER_CONFIG_DIR="$DIR/pyinstaller-cache"
unset QT_PLUGIN_PATH 2>/dev/null || true
echo "Building (this takes a few minutes)..."
"$VENV/bin/python" tools/build.py 2>&1 | tee "$DIR/build.log"
"$VENV/bin/python" - "$APP/dist/BUILD-REPORT.json" <<'PY'
import json, sys
report = json.load(open(sys.argv[1])); test = report.get('frozen_self_test', {})
print('\nBuilt Project Memory Setup', report['product_version'], '| its own check:', 'passed' if test.get('ok') and test.get('setup_selection_ready') else 'NOT passed')
PY
open "$APP/dist"
printf '\nDone. The folder that opened holds "Project Memory Setup": double-click it to install or update.\nIf something went wrong, build.log next to this file says what.\n'
