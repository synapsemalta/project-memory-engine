#!/bin/sh
# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
# Project Memory v6.0.4 checkpoint entry point.
# Usage: checkpoint.sh PAYLOAD_JSON TRIGGER [checkpoint identity/options]

set -eu

if [ "$#" -lt 2 ]; then
    echo "usage: checkpoint.sh PAYLOAD_JSON TRIGGER [--host HOST --host-session-id SESSION ...]" >&2
    exit 64
fi

payload_json=$1
trigger=$2
shift 2

script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
db_path=${PROJECT_MEMORY_DB_PATH:-"$script_dir/../memory.sqlite"}
helper="$script_dir/memory_db.py"

if [ -n "${PROJECT_MEMORY_PYTHON:-}" ]; then
    python_exe=$PROJECT_MEMORY_PYTHON
elif command -v python3 >/dev/null 2>&1; then
    python_exe=python3
elif command -v python >/dev/null 2>&1; then
    python_exe=python
else
    echo "checkpoint.sh: Python 3 was not found; set PROJECT_MEMORY_PYTHON to its executable path." >&2
    exit 69
fi

exec "$python_exe" "$helper" "$db_path" checkpoint \
    --from-json "$payload_json" --trigger "$trigger" "$@"
