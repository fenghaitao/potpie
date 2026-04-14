#!/usr/bin/env bash
# setup-scip-python.sh — Build scip-python from the local submodule and install
# it into ./.node_local/ (a project-local npm global prefix, analogous to .venv/).
#
# The script is idempotent: it skips the build and install steps if the binary
# already exists and no TypeScript source files are newer than it.
#
# Prerequisites:
#   - Node.js >=16 and npm on PATH
#     On Intel NFS: export PATH=/usr/intel/pkgs/node/20.11.0/bin:$PATH
#   - scip-python submodule initialised:
#     git submodule update --init scip-python
#
# Usage:
#   bash scripts/setup-scip-python.sh     # run from repo root (one-shot setup)
#
# After this script succeeds, scip-python is installed at:
#   ./.node_local/bin/scip-python         (npm -g --prefix .node_local install)
#

_setup_scip_python() {
    # Run body in a function so that:
    #   1. `set -euo pipefail` is scoped here and does not bleed into the
    #      parent shell when this file is sourced.
    #   2. `return` instead of `exit` is used throughout, so sourcing never
    #      kills the calling terminal.
    set -euo pipefail

    # ── Resolve repo root (works whether script is sourced or executed) ───────
    local SCRIPT_DIR
    SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    local REPO_ROOT
    REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
    local SCIP_PKG="$REPO_ROOT/scip-python/packages/pyright-scip"
    local NODE_LOCAL="$REPO_ROOT/.node_local"
    local SCIP_BIN="$NODE_LOCAL/bin/scip-python"

    # ── Prerequisite: Node.js / npm ───────────────────────────────────────────
    if ! command -v npm >/dev/null 2>&1; then
        echo "Error: npm not found. Install Node.js ≥16 before running this script."
        echo "  On Intel NFS: export PATH=/usr/intel/pkgs/node/20.11.0/bin:\$PATH"
        return 1
    fi

    local NODE_VERSION
    NODE_VERSION=$(node --version 2>/dev/null | sed 's/v//')
    local NODE_MAJOR="${NODE_VERSION%%.*}"
    if [[ "$NODE_MAJOR" -lt 16 ]]; then
        echo "Error: Node.js ≥16 required (found v${NODE_VERSION})."
        return 1
    fi

    # ── Check the submodule is present ───────────────────────────────────────
    if [[ ! -f "$SCIP_PKG/package.json" ]]; then
        echo "Error: scip-python submodule not found at $SCIP_PKG"
        echo "  Run: git submodule update --init scip-python"
        return 1
    fi

    local SRC_CHANGED=false
    if [[ ! -f "$SCIP_BIN" ]]; then
        SRC_CHANGED=true
    else
        # Rebuild if any TypeScript source is newer than the installed binary
        if find "$SCIP_PKG/src" -name "*.ts" -newer "$SCIP_BIN" | grep -q .; then
            SRC_CHANGED=true
        fi
    fi

    if [[ "$SRC_CHANGED" == "true" ]]; then
        echo "Installing scip-python workspace dependencies..."
        (cd "$REPO_ROOT/scip-python" && npm install --prefer-offline 2>&1 | tail -3)

        echo "Building scip-python (webpack)..."
        (cd "$SCIP_PKG" && npm install 2>&1 | tail -5)
        (cd "$SCIP_PKG" && npm run build 2>&1 | tail -5)
        echo "✓ Build complete"

        echo "Installing scip-python into $NODE_LOCAL ..."
        npm install -g --prefix "$NODE_LOCAL" "$SCIP_PKG"
        chmod +x "$SCIP_BIN"
        echo "✓ Installed: $SCIP_BIN"
    else
        echo "✓ $SCIP_BIN bundle up-to-date, skipping rebuild"
    fi


    echo "✓ scip-python ready: $SCIP_BIN"

    # ── Write SCIP_PYTHON_BIN into .env at repo root ──────────────────────────
    local ENV_FILE="$REPO_ROOT/.env"
    if [[ -f "$ENV_FILE" ]] && grep -q "^SCIP_PYTHON_BIN=" "$ENV_FILE"; then
        sed -i "s|^SCIP_PYTHON_BIN=.*|SCIP_PYTHON_BIN=$SCIP_BIN|" "$ENV_FILE"
    else
        printf '\nSCIP_PYTHON_BIN=%s\n' "$SCIP_BIN" >> "$ENV_FILE"
    fi
    echo "✓ SCIP_PYTHON_BIN set in $ENV_FILE"
}

_setup_scip_python
unset -f _setup_scip_python