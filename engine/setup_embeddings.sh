#!/usr/bin/env bash
# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
# Project Memory v6 — guided setup for optional tier 2 (local embedding vectors).
# Continuity Guard itself is dependency-free and does not use embeddings.
#
# Detects Ollama, offers to install it (never silently), starts the service,
# pulls the embedding model, then verifies that Project Memory can see it.
#
# Usage:
#   bash setup_embeddings.sh [--yes] [--model NAME] [--endpoint URL] [--db PATH]
#
#   --yes        Non-interactive: proceed without asking for confirmation.
#   --model      Embedding model to pull (default: qwen3-embedding:0.6b).
#   --endpoint   Ollama endpoint to verify against (default: http://localhost:11434).
#   --db         Path to memory.sqlite for the verification step
#                (default: project_memory/memory.sqlite, skipped if absent).
#
# Idempotent and safe to re-run. Exits non-zero on any failure, after printing
# the matching section of references/SETUP-EMBEDDINGS.md.

set -u

MODEL="qwen3-embedding:0.6b"
ENDPOINT="http://localhost:11434"
DB="project_memory/memory.sqlite"
ASSUME_YES=0

while [ $# -gt 0 ]; do
  case "$1" in
    --yes|-y)    ASSUME_YES=1; shift ;;
    --model)     MODEL="${2:-}"; shift 2 ;;
    --endpoint)  ENDPOINT="${2:-}"; shift 2 ;;
    --db)        DB="${2:-}"; shift 2 ;;
    -h|--help)   sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "Unknown option: $1" >&2; exit 64 ;;
  esac
done

OS="$(uname -s)"
PY="python3"
command -v python3 >/dev/null 2>&1 || PY="python"

say()  { printf '%s\n' "$*"; }
step() { printf '\n== %s\n' "$*"; }
warn() { printf '%s\n' "$*" >&2; }

manual_help() {
  warn ""
  warn "----------------------------------------------------------------"
  warn "Automatic setup did not complete. Manual instructions:"
  case "$OS" in
    Darwin)
      warn "  macOS:"
      warn "    brew install ollama && brew services start ollama"
      warn "    (or download the .dmg from https://ollama.com/download)"
      warn "    ollama pull $MODEL"
      ;;
    Linux)
      warn "  Linux:"
      warn "    curl -fsSL https://ollama.com/install.sh | sh"
      warn "    systemctl start ollama    # or: ollama serve &"
      warn "    ollama pull $MODEL"
      ;;
    *)
      warn "  See https://ollama.com/download for your platform, then:"
      warn "    ollama pull $MODEL"
      ;;
  esac
  warn ""
  warn "  Verify:  curl $ENDPOINT/api/tags"
  warn "  Full tutorial: references/SETUP-EMBEDDINGS.md"
  warn "----------------------------------------------------------------"
}

confirm() {
  # $1 = prompt. Returns 0 to proceed.
  if [ "$ASSUME_YES" -eq 1 ]; then
    say "(--yes given; proceeding without asking)"
    return 0
  fi
  if [ ! -t 0 ]; then
    warn "Not running interactively and --yes was not given. Refusing to install."
    return 1
  fi
  printf '%s [y/N] ' "$1"
  read -r reply
  case "$reply" in
    [yY]|[yY][eE][sS]) return 0 ;;
    *) return 1 ;;
  esac
}

endpoint_up() {
  curl -fsS --max-time 3 "$ENDPOINT/api/tags" >/dev/null 2>&1
}

model_present() {
  curl -fsS --max-time 5 "$ENDPOINT/api/tags" 2>/dev/null | grep -q "${MODEL%%:*}"
}

say "Project Memory — tier 2 (local semantic search) setup"
say "  OS:       $OS"
say "  Model:    $MODEL"
say "  Endpoint: $ENDPOINT"
say ""
say "Everything runs locally. Nothing is sent to any cloud service."

# ── 1. Ollama present? ─────────────────────────────────────────────────────
step "Checking for Ollama"
if command -v ollama >/dev/null 2>&1; then
  say "Ollama is already installed: $(command -v ollama)"
else
  case "$OS" in
    Darwin)
      if command -v brew >/dev/null 2>&1; then
        INSTALL_CMD="brew install ollama"
      else
        warn "Ollama is not installed and Homebrew was not found."
        warn "Download the installer from https://ollama.com/download, then re-run this script."
        manual_help
        exit 1
      fi
      ;;
    Linux)
      INSTALL_CMD="curl -fsSL https://ollama.com/install.sh | sh"
      ;;
    *)
      warn "Unsupported OS for automatic install: $OS"
      manual_help
      exit 1
      ;;
  esac

  say "Ollama is not installed."
  say ""
  say "  This will install: Ollama (a local model runtime, ~100MB)"
  say "  By running:        $INSTALL_CMD"
  say "  Then download:     $MODEL (~600MB, one time)"
  say ""
  if ! confirm "Proceed?"; then
    say "Cancelled. Nothing was installed. Project Memory keeps working at tier 1."
    exit 0
  fi
  step "Installing Ollama"
  if ! sh -c "$INSTALL_CMD"; then
    warn "Install command failed."
    manual_help
    exit 1
  fi
fi

# ── 2. Service running? ────────────────────────────────────────────────────
step "Checking the Ollama service"
if endpoint_up; then
  say "Service is already responding at $ENDPOINT"
else
  say "Service is not responding — starting it."
  case "$OS" in
    Darwin)
      if command -v brew >/dev/null 2>&1; then
        brew services start ollama >/dev/null 2>&1 || true
      fi
      ;;
    Linux)
      if command -v systemctl >/dev/null 2>&1; then
        systemctl start ollama >/dev/null 2>&1 || sudo systemctl start ollama >/dev/null 2>&1 || true
      fi
      ;;
  esac
  if ! endpoint_up; then
    say "Falling back to starting 'ollama serve' in the background."
    nohup ollama serve >/dev/null 2>&1 &
  fi
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    endpoint_up && break
    sleep 1
  done
  if ! endpoint_up; then
    warn "Could not reach $ENDPOINT after starting the service."
    manual_help
    exit 1
  fi
  say "Service is up."
fi

# ── 3. Model present? ──────────────────────────────────────────────────────
step "Checking for the embedding model"
if model_present; then
  say "$MODEL is already downloaded."
else
  say "$MODEL is not downloaded yet (~600MB for the default model)."
  if ! confirm "Download it now?"; then
    say "Cancelled. Project Memory keeps working at tier 1."
    exit 0
  fi
  if ! ollama pull "$MODEL"; then
    warn "'ollama pull $MODEL' failed."
    manual_help
    exit 1
  fi
fi

# ── 4. Verify ──────────────────────────────────────────────────────────────
step "Verifying"
if ! endpoint_up; then
  warn "Endpoint stopped responding."
  manual_help
  exit 1
fi
say "Endpoint OK: $ENDPOINT/api/tags"

if [ -f "$DB" ]; then
  SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
  HELPER="$(dirname "$DB")/scripts/memory_db.py"
  [ -f "$HELPER" ] || HELPER="$SCRIPT_DIR/memory_db.py"
  if [ -f "$HELPER" ]; then
    say "Running: $PY $HELPER $DB probe_embeddings"
    if ! MEMORY_EMBED_ENDPOINT="$ENDPOINT" "$PY" "$HELPER" "$DB" probe_embeddings; then
      warn "probe_embeddings reported a problem."
      manual_help
      exit 1
    fi
    say ""
    say "Backfilling vectors for rows already in memory (safe to interrupt)..."
    MEMORY_EMBED_ENDPOINT="$ENDPOINT" "$PY" "$HELPER" "$DB" reindex_embeddings || true
  else
    warn "Could not locate memory_db.py — skipping the Project Memory check."
  fi
else
  say "No database at $DB — skipping the Project Memory check."
  say "Run this once a project_memory/ folder exists:"
  say "  $PY project_memory/scripts/memory_db.py project_memory/memory.sqlite probe_embeddings"
fi

step "Done"
say "Active retrieval tier: 2 (FTS5 + tags + local vectors)"
say "Set embeddings.mode to 'off' in project_memory/config.yaml to disable this at any time."
exit 0
