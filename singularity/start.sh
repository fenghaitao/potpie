#!/bin/bash
set -e

# Run from project root
SINGULARITY_COMPOSE="$(cd "$(dirname "$0")" && pwd)/singularity-compose/.venv/bin/singularity-compose"
cd "$(dirname "$0")/.."

# Initialize git submodules when .gitmodules exists but submodules were not fetched
# (e.g. clone without --recurse-submodules).  Lines starting with "-" in
# `git submodule status` mean the submodule is not checked out.
if [ -f .gitmodules ] && git rev-parse --git-dir &>/dev/null; then
  if git submodule status 2>/dev/null | grep -q '^-'; then
    echo "[prereq] Git submodules not checked out — running git submodule update --init --recursive ..."
    git submodule update --init --recursive
  fi
fi

# ── Prerequisite tool checks / installation ───────────────────────────────────

# ── cargo (Rust toolchain) ────────────────────────────────────────────────────
# Required to build dfa/dls binaries from the dml-language-server submodule.
if ! command -v cargo &>/dev/null; then
    if [ ! -f "$HOME/.cargo/bin/cargo" ]; then
        echo "[prereq] cargo not found — installing Rust via rustup ..."
        curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --no-modify-path
    fi
    # Make cargo available in the current shell
    # shellcheck source=/dev/null
    source "$HOME/.cargo/env"
    echo "[prereq] cargo installed: $(cargo --version)"
else
    echo "[prereq] cargo already available: $(cargo --version)"
fi

# ── Node.js / npm (via nvm) ───────────────────────────────────────────────────
# Required by scip-python (Node.js CLI).
# Load nvm if available, then ensure the latest LTS Node.js is active.
# shellcheck source=/dev/null
[ -s "$HOME/.nvm/nvm.sh" ] && source "$HOME/.nvm/nvm.sh"

if ! command -v nvm &>/dev/null; then
    echo "[prereq] WARNING: nvm not found — cannot manage Node.js automatically."
    echo "         Install nvm (https://github.com/nvm-sh/nvm) and re-run start.sh,"
    echo "         or ensure node/npm are on PATH and install scip-python manually."
else
    echo "[prereq] Installing/updating Node.js via nvm ..."
    nvm install node
    nvm use node
    echo "[prereq] node active: $(node --version), npm: $(npm --version)"
fi

# ─────────────────────────────────────────────────────────────────────────────

# Copy .env templates if .env files don't exist
[ -f .env ] || cp .env.template .env
[ -f potpie-ui/.env ] || cp potpie-ui/.env.template potpie-ui/.env

source .env

# Setup local scip-python
source scripts/setup-scip-python.sh

# Set up Service Account Credentials
export GOOGLE_APPLICATION_CREDENTIALS="./service-account.json"

# Check if the credentials file exists — only warn in production mode.
# In developmentMode GCP credentials are not required.
if [ ! -f "$GOOGLE_APPLICATION_CREDENTIALS" ] && [ "${isDevelopmentMode:-disabled}" != "enabled" ]; then
    echo "Warning: Service Account Credentials file not found at $GOOGLE_APPLICATION_CREDENTIALS"
    echo "Please ensure the service-account.json file is in the current directory if you are working outside developmentMode"
fi

# ── Per-user-per-machine port management ─────────────────────────────────────
# Multiple users may share the same machine, and the same user may VNC into
# multiple machines from a shared NFS home.  Session files are keyed by
# "<user>@<hostname>" so each (user, machine) pair gets its own independent
# set of ports while remaining isolated from other combinations.
#
# Behaviour on start:
#   - Same user, same machine, services already healthy → reuse, skip startup.
#   - Same user, same machine, services dead            → clean up, start fresh.
#   - Same user, different machine                      → independent session.
#
# Session state is managed exclusively by the Discovery Server.
# Its location is recorded in .potpie-sessions/<user>@<host>.discovery.

POTPIE_USER="${USER:-$(id -un)}"
POTPIE_HOST="$(hostname -s 2>/dev/null || hostname)"
SESSION_KEY="${POTPIE_USER}@${POTPIE_HOST}"
SESSION_DIR="${PWD}/.potpie-sessions"
DISCOVERY_FILE="${SESSION_DIR}/${SESSION_KEY}.discovery"
mkdir -p "$SESSION_DIR"

# Parse flags.  --force bypasses the cross-machine conflict guard.
POTPIE_FORCE=0
for _arg in "$@"; do [ "$_arg" = "--force" ] && POTPIE_FORCE=1; done

# ── Cross-machine conflict detection ─────────────────────────────────────────
# .potpie-sessions/ lives inside the repo on shared NFS.  If another
# <user>@<otherhost>.discovery file exists it means this user started the
# backend from this same repo path on a DIFFERENT machine — a conflict because
# all machines share singularity/potpie-data/ (neo4j store_lock, etc.).
#
# Without --force: abort with instructions.
# With    --force: delete the stale discovery file(s) and data locks.
CROSS_MACHINE_DISCOVERYS=()
for _cdf in "${SESSION_DIR}/${POTPIE_USER}@"*.discovery; do
    [ -f "$_cdf" ] || continue
    [ "$_cdf" = "$DISCOVERY_FILE" ] && continue
    CROSS_MACHINE_DISCOVERYS+=("$_cdf")
done

if [ "${#CROSS_MACHINE_DISCOVERYS[@]}" -gt 0 ]; then
    _other_hosts=$(python3 -c "
import json, sys, os
hosts = []
for p in sys.argv[1:]:
    # discovery file is named <user>@<host>.discovery
    base = os.path.basename(p)
    hosts.append(base.split('@', 1)[-1].replace('.discovery', '') if '@' in base else p)
print(', '.join(hosts))
" "${CROSS_MACHINE_DISCOVERYS[@]}" 2>/dev/null || printf '%s ' "${CROSS_MACHINE_DISCOVERYS[@]}")

    if [ "$POTPIE_FORCE" -eq 0 ]; then
        echo ""
        echo "ERROR: Backend services for '${POTPIE_USER}' appear to be"
        echo "       running from this repo on another machine: ${_other_hosts}"
        echo ""
        echo "The shared data directory (singularity/potpie-data/) may be locked"
        echo "by neo4j / postgres on that machine.  Options:"
        echo ""
        echo "  1. SSH to the other machine and stop services there first:"
        echo "       bash singularity/stop.sh"
        echo ""
        echo "  2. Force-start on THIS machine (clears stale locks from dead processes):"
        echo "       bash singularity/start.sh --force"
        echo ""
        exit 1
    fi

    echo "--force: removing stale cross-machine discovery file(s) and data locks..."
    for _cdf in "${CROSS_MACHINE_DISCOVERYS[@]}"; do
        # Best-effort: ask that machine's Discovery Server to clean up
        _cdport=$(python3 -c "import json; print(json.load(open('$_cdf'))['port'])" 2>/dev/null || true)
        [ -n "$_cdport" ] && curl -sf -X DELETE \
            "http://127.0.0.1:${_cdport}/session/${SESSION_KEY}" >/dev/null 2>&1 || true
        rm -f "$_cdf"
        echo "  removed cross-machine discovery file: $_cdf"
    done
    find singularity/potpie-data/neo4j/data -name "store_lock" -delete 2>/dev/null || true
    find singularity/potpie-data/neo4j/data -name "database_lock" -delete 2>/dev/null || true
    find singularity/potpie-data/neo4j/data -name "write.lock" -delete 2>/dev/null || true
    echo "  neo4j lock file(s) cleared."
fi

# Probe whether a TCP port is accepting connections on localhost.
_port_open() { (echo >/dev/tcp/127.0.0.1/$1) >/dev/null 2>&1; }

# ── Discovery Server bootstrap ────────────────────────────────────────────────
# The Discovery Server is a lightweight FastAPI process that owns port
# allocation and session lifecycle.  One instance runs per user per machine.
#
# It writes .potpie-sessions/<user>@<host>.discovery: {"port": N, "pid": M}
# All other scripts find it via that file.

# Check if the Discovery Server for this user@machine is alive.
_discovery_running() {
    local dfile="$1"
    [ -f "$dfile" ] || return 1
    local port pid
    port=$(python3 -c "import json; print(json.load(open('$dfile'))['port'])" 2>/dev/null) || return 1
    pid=$(python3  -c "import json; print(json.load(open('$dfile'))['pid'])"  2>/dev/null) || return 1
    kill -0 "$pid" 2>/dev/null || return 1   # PID must exist
    curl -sf "http://127.0.0.1:${port}/health" >/dev/null 2>&1 || return 1
    echo "$port"
}

DISCOVERY_TMP="${SESSION_DIR}/${SESSION_KEY}.discovery.tmp"

if DISCOVERY_PORT=$(_discovery_running "$DISCOVERY_FILE"); then
    echo "Discovery Server already running on port ${DISCOVERY_PORT}."
else
    echo "Starting Discovery Server..."

    # Kill any stale PID recorded in the existing discovery file.
    # This handles the case where the Python server died but its 'uv run'
    # wrapper process (or a direct python process) is still alive — causing the
    # next _discovery_running() call to succeed on kill-0 but fail on curl,
    # which would start a second orphaned discovery process.
    #
    # IMPORTANT: check /proc/<pid>/cmdline before killing to avoid hitting a
    # recycled PID that now belongs to an unrelated OS process (PIDs wrap around
    # quickly on a busy self-hosted CI runner).
    if [ -f "$DISCOVERY_FILE" ]; then
        _stale_pid=$(python3 -c "import json; print(json.load(open('$DISCOVERY_FILE')).get('pid',''))" 2>/dev/null || true)
        if [ -n "$_stale_pid" ] && kill -0 "$_stale_pid" 2>/dev/null; then
            _cmdline=$(tr '\0' ' ' < "/proc/${_stale_pid}/cmdline" 2>/dev/null || true)
            if echo "$_cmdline" | grep -q "potpie.discovery"; then
                kill "$_stale_pid" 2>/dev/null || true
                echo "Killed stale discovery process PID ${_stale_pid}."
            else
                echo "PID ${_stale_pid} is alive but is not a potpie.discovery process (cmdline: ${_cmdline:0:80}) — skipping kill."
            fi
        fi
    fi

    rm -f "$DISCOVERY_TMP"
    NEO4J_DATA_PATH="${PWD}/singularity/potpie-data/neo4j/data"
    DISCOVERY_LOG="${SESSION_DIR}/${SESSION_KEY}.discovery.log"
    # Log stdout/stderr: on failure this explains crashes (imports, uv lock, ports 8765–8775 in use).
    : >"$DISCOVERY_LOG"
    PYTHONPATH="${PWD}" uv run python -m potpie.discovery \
        --port-file "$DISCOVERY_TMP" \
        --neo4j-data "$NEO4J_DATA_PATH" >>"$DISCOVERY_LOG" 2>&1 &
    DISCO_PID=$!

    # Wait for the port file (written before uvicorn binds). Allow extra time for cold
    # `uv run` / heavy imports on NFS or first sync.  Default raised to 300s because
    # on an NFS-backed runner the Python import chain (FastAPI, uvicorn, etc.) can
    # easily exceed the old 60s default.
    DISCOVERY_STARTUP_WAIT_SEC="${DISCOVERY_STARTUP_WAIT_SEC:-300}"
    _disco_deadline=$((DISCOVERY_STARTUP_WAIT_SEC * 2))
    for _i in $(seq 1 "$_disco_deadline"); do
        [ -f "$DISCOVERY_TMP" ] && break
        sleep 0.5
    done
    if [ ! -f "$DISCOVERY_TMP" ]; then
        echo "ERROR: Discovery Server did not write its port file within ${DISCOVERY_STARTUP_WAIT_SEC}s."
        if kill -0 "$DISCO_PID" 2>/dev/null; then
            echo "Process ${DISCO_PID} is still running but never wrote ${DISCOVERY_TMP} (stuck during import or uv?)."
        else
            echo "Discovery process exited before writing the port file (see log below)."
        fi
        echo "Log: ${DISCOVERY_LOG}"
        tail -n 80 "$DISCOVERY_LOG" 2>/dev/null || true
        echo "Tip: run manually from repo root: PYTHONPATH=\"\${PWD}\" uv run python -m potpie.discovery --port-file /tmp/potpie-disco.port"
        kill "$DISCO_PID" 2>/dev/null || true
        exit 1
    fi
    DISCOVERY_PORT=$(cat "$DISCOVERY_TMP")
    rm -f "$DISCOVERY_TMP"

    # Persist discovery metadata so other scripts and CLI can find the server.
    python3 -c "
import json
json.dump({'port': ${DISCOVERY_PORT}, 'pid': ${DISCO_PID}}, open('${DISCOVERY_FILE}', 'w'))
"
    # Wait for the HTTP server to accept connections (max 10 s).
    for _i in $(seq 1 20); do
        curl -sf "http://127.0.0.1:${DISCOVERY_PORT}/health" >/dev/null 2>&1 && break
        sleep 0.5
    done
    echo "Discovery Server started on port ${DISCOVERY_PORT}."
fi

# ── Session creation via Discovery API ───────────────────────────────────────
# POST /session returns a new session (or reuses an existing healthy one) with
# dynamically allocated ports for all backend services.

echo "Requesting session from Discovery Server..."
SESSION_RESPONSE=$(curl -sf -X POST "http://127.0.0.1:${DISCOVERY_PORT}/session" \
    -H "Content-Type: application/json" \
    -d "{\"session_id\": \"${SESSION_KEY}\", \"user\": \"${POTPIE_USER}\", \"host\": \"${POTPIE_HOST}\"}" \
    2>/dev/null) || {
    echo "ERROR: Failed to create session via Discovery Server."
    exit 1
}

# Extract allocated ports from the JSON response.
POSTGRES_PORT=$(python3   -c "import json,sys; d=json.loads(sys.argv[1]); print(d['ports']['postgres'])"   "$SESSION_RESPONSE")
REDIS_PORT=$(python3      -c "import json,sys; d=json.loads(sys.argv[1]); print(d['ports']['redis'])"      "$SESSION_RESPONSE")
SNG_NEO4J_BOLT_PORT=$(python3 -c "import json,sys; d=json.loads(sys.argv[1]); print(d['ports']['neo4j_bolt'])" "$SESSION_RESPONSE")
SNG_NEO4J_HTTP_PORT=$(python3 -c "import json,sys; d=json.loads(sys.argv[1]); print(d['ports']['neo4j_http'])" "$SESSION_RESPONSE")
API_PORT=$(python3        -c "import json,sys; d=json.loads(sys.argv[1]); print(d['ports']['api'])"        "$SESSION_RESPONSE")
# Phoenix ports use .get() for backward-compatibility: an older Discovery Server
# that pre-dates Phoenix support will not include these keys.  If they are absent
# we restart the Discovery Server so the new code is picked up.
PHOENIX_PORT=$(python3    -c "import json,sys; d=json.loads(sys.argv[1]); print(d['ports'].get('phoenix', ''))"      "$SESSION_RESPONSE")
PHOENIX_GRPC_PORT=$(python3 -c "import json,sys; d=json.loads(sys.argv[1]); print(d['ports'].get('phoenix_grpc', ''))" "$SESSION_RESPONSE")

if [ -z "$PHOENIX_PORT" ] || [ -z "$PHOENIX_GRPC_PORT" ]; then
    echo "WARNING: Discovery Server does not expose Phoenix ports (older version detected). Restarting..."
    _old_disco_pid=$(python3 -c "import json; print(json.load(open('${DISCOVERY_FILE}')).get('pid',''))" 2>/dev/null || true)
    if [ -n "$_old_disco_pid" ] && kill -0 "$_old_disco_pid" 2>/dev/null; then
        _cmdline=$(tr '\0' ' ' < "/proc/${_old_disco_pid}/cmdline" 2>/dev/null || true)
        if echo "$_cmdline" | grep -q "potpie.discovery"; then
            kill "$_old_disco_pid" 2>/dev/null || true
            echo "Killed old Discovery Server PID ${_old_disco_pid}."
        fi
    fi
    rm -f "${DISCOVERY_FILE}"

    # Start a fresh Discovery Server with updated code.
    rm -f "$DISCOVERY_TMP"
    NEO4J_DATA_PATH="${PWD}/singularity/potpie-data/neo4j/data"
    DISCOVERY_LOG="${SESSION_DIR}/${SESSION_KEY}.discovery.log"
    : >>"$DISCOVERY_LOG"
    PYTHONPATH="${PWD}" uv run python -m potpie.discovery \
        --port-file "$DISCOVERY_TMP" \
        --neo4j-data "$NEO4J_DATA_PATH" >>"$DISCOVERY_LOG" 2>&1 &
    DISCO_PID=$!

    DISCOVERY_STARTUP_WAIT_SEC="${DISCOVERY_STARTUP_WAIT_SEC:-300}"
    _disco_deadline=$((DISCOVERY_STARTUP_WAIT_SEC * 2))
    for _i in $(seq 1 "$_disco_deadline"); do
        [ -f "$DISCOVERY_TMP" ] && break
        sleep 0.5
    done
    if [ ! -f "$DISCOVERY_TMP" ]; then
        echo "ERROR: Restarted Discovery Server did not write its port file within ${DISCOVERY_STARTUP_WAIT_SEC}s."
        kill "$DISCO_PID" 2>/dev/null || true
        exit 1
    fi
    DISCOVERY_PORT=$(cat "$DISCOVERY_TMP")
    rm -f "$DISCOVERY_TMP"
    python3 -c "
import json
json.dump({'port': ${DISCOVERY_PORT}, 'pid': ${DISCO_PID}}, open('${DISCOVERY_FILE}', 'w'))
"
    for _i in $(seq 1 20); do
        curl -sf "http://127.0.0.1:${DISCOVERY_PORT}/health" >/dev/null 2>&1 && break
        sleep 0.5
    done
    echo "Restarted Discovery Server on port ${DISCOVERY_PORT}."

    # Re-request the session from the refreshed server.
    SESSION_RESPONSE=$(curl -sf -X POST "http://127.0.0.1:${DISCOVERY_PORT}/session" \
        -H "Content-Type: application/json" \
        -d "{\"session_id\": \"${SESSION_KEY}\", \"user\": \"${POTPIE_USER}\", \"host\": \"${POTPIE_HOST}\"}" \
        2>/dev/null) || {
        echo "ERROR: Failed to create session via refreshed Discovery Server."
        exit 1
    }
    PHOENIX_PORT=$(python3    -c "import json,sys; d=json.loads(sys.argv[1]); print(d['ports']['phoenix'])"      "$SESSION_RESPONSE")
    PHOENIX_GRPC_PORT=$(python3 -c "import json,sys; d=json.loads(sys.argv[1]); print(d['ports']['phoenix_grpc'])" "$SESSION_RESPONSE")
fi

POSTGRES_SERVER=$(python3 -c "import json,sys; d=json.loads(sys.argv[1]); print(d['postgres_server'])"    "$SESSION_RESPONSE")
NEO4J_URI=$(python3       -c "import json,sys; d=json.loads(sys.argv[1]); print(d['neo4j_uri'])"          "$SESSION_RESPONSE")
REDIS_URL=$(python3       -c "import json,sys; d=json.loads(sys.argv[1]); print(d['redis_url'])"          "$SESSION_RESPONSE")
REDISPORT="${REDIS_PORT}"

echo "Allocated ports for ${SESSION_KEY}:"
echo "  postgres:    ${POSTGRES_PORT}"
echo "  redis:       ${REDIS_PORT}"
echo "  neo4j bolt:  ${SNG_NEO4J_BOLT_PORT}"
echo "  neo4j http:  ${SNG_NEO4J_HTTP_PORT}"
echo "  api:         ${API_PORT}"
echo "  phoenix:     ${PHOENIX_PORT}"
echo "  phoenix grpc:${PHOENIX_GRPC_PORT}"

# ── Update .env with the allocated ports ─────────────────────────────────────
# This runs for BOTH the "reuse" and "fresh start" paths so that any tool or
# script that reads .env directly (e.g. potpie_cli.py via load_dotenv) always
# sees the correct, current port numbers without needing to query the Discovery
# Server itself.
_dotenv_set() {
    local key="$1" value="$2" file=".env"
    if grep -q "^${key}=" "$file" 2>/dev/null; then
        sed -i "s|^${key}=.*|${key}=${value}|" "$file"
    else
        printf '%s=%s\n' "$key" "$value" >> "$file"
    fi
}
[ -f .env ] || cp .env.template .env
_dotenv_set "POSTGRES_SERVER"  "${POSTGRES_SERVER}"
_dotenv_set "NEO4J_URI"        "${NEO4J_URI}"
_dotenv_set "NEO4J_HTTP_PORT"  "${SNG_NEO4J_HTTP_PORT}"
_dotenv_set "REDISHOST"        "127.0.0.1"
_dotenv_set "REDISPORT"        "${REDIS_PORT}"
_dotenv_set "BROKER_URL"       "${REDIS_URL}"
_dotenv_set "API_PORT"         "${API_PORT}"
_dotenv_set "API_URL"          "http://localhost:${API_PORT}"
_dotenv_set "PHOENIX_PORT"     "${PHOENIX_PORT}"
_dotenv_set "PHOENIX_GRPC_PORT" "${PHOENIX_GRPC_PORT}"
echo "[start.sh] .env updated with dynamically allocated ports."

# ── Update potpie-ui/.env so the UI frontend points to the correct API port ──
# IMPORTANT: NEXT_PUBLIC_* vars in Next.js are compiled into the client-side
# bundle when the dev server starts — they are NOT re-read on each page request.
# Changing .env only takes effect after the Next.js dev server is restarted.
# start.sh handles this restart automatically in the fresh-start path below.
if [ -f "potpie-ui/.env" ]; then
    _dotenv_ui_set() {
        local key="$1" value="$2" file="potpie-ui/.env"
        if grep -q "^${key}=" "$file" 2>/dev/null; then
            sed -i "s|^${key}=.*|${key}=${value}|" "$file"
        else
            printf '%s=%s\n' "$key" "$value" >> "$file"
        fi
    }
    _dotenv_ui_set "NEXT_PUBLIC_BASE_URL"              "http://localhost:${API_PORT}"
    _dotenv_ui_set "NEXT_PUBLIC_CONVERSATION_BASE_URL" "http://localhost:${API_PORT}"
    _dotenv_ui_set "NEXT_PUBLIC_SUBSCRIPTION_BASE_URL" "http://localhost:${API_PORT}"
    echo "[start.sh] potpie-ui/.env updated: API URLs → http://localhost:${API_PORT}"
fi

# ── Check if session is already healthy (reuse) ───────────────────────────────
# The Discovery Server returns existing ports when the session is still alive.
# Verify the services actually respond before skipping the full startup.
if _port_open "$POSTGRES_PORT" && _port_open "$REDIS_PORT" && \
   _port_open "$SNG_NEO4J_BOLT_PORT" && \
   _port_open "$PHOENIX_PORT" && \
   curl -sf "http://localhost:${API_PORT}/health" >/dev/null 2>&1; then
    echo "Potpie backend for ${SESSION_KEY} is already running and healthy — reusing."
    export POSTGRES_SERVER NEO4J_URI REDISPORT REDIS_URL API_PORT
    echo "Potpie is running!"
    exit 0
fi

# Services are not responding → start fresh.
# Clean up any stale processes recorded in the Discovery Server.
_disco_cleanup() {
    # Fetch current PIDs from Discovery Server and kill them
    local pids_json
    pids_json=$(curl -sf "http://127.0.0.1:${DISCOVERY_PORT}/session/${SESSION_KEY}" \
        2>/dev/null | python3 -c "import json,sys; d=json.load(sys.stdin); [print(p) for p in d.get('pids',{}).values()]" 2>/dev/null) || true
    for _pid in $pids_json; do
        kill "$_pid" 2>/dev/null || true
    done
}
_disco_cleanup
bash singularity/down.sh 2>/dev/null || true
# Remove all stale neo4j lock files (store_lock, per-db database_lock, Lucene write.lock).
# Must use separate find calls or grouped parens because -o without parens doesn't apply
# -delete to all conditions.
find singularity/potpie-data/neo4j/data -name "store_lock" -delete 2>/dev/null || true
find singularity/potpie-data/neo4j/data -name "database_lock" -delete 2>/dev/null || true
find singularity/potpie-data/neo4j/data -name "write.lock" -delete 2>/dev/null || true

# Export port numbers so up.sh and the container env scripts pick them up.
export POSTGRES_PORT REDIS_PORT SNG_NEO4J_BOLT_PORT SNG_NEO4J_HTTP_PORT API_PORT
export POSTGRES_SERVER NEO4J_URI REDISPORT REDIS_URL

echo "Starting Singularity services..."
bash singularity/up.sh

# Fallback: explicitly start services if singularity-compose background: true did not launch them.
# These are idempotent - safe to uncomment if services fail to start automatically.
# echo "Starting postgres..."
# singularity exec instance://postgres1 pg_ctl -D /var/lib/postgresql/data -l /var/lib/postgresql/data/postgres.log start 2>&1 || true
# echo "Starting redis..."
# singularity exec instance://redis1 redis-cli ping 2>/dev/null | grep -q PONG || \
#   singularity exec instance://redis1 redis-server /data/redis-runtime.conf --daemonize yes 2>&1 || true
# Neo4j 2026+ starts automatically via the container image's own entrypoint
# (docker-entrypoint.sh → neo4j console) when the Singularity instance starts.
# Do NOT call 'neo4j start' explicitly — it would create a second neo4j process
# and fail with a store_lock conflict against the already-running instance.
#
# Application-level vars (NEO4J_URI, NEO4J_USERNAME, NEO4J_PASSWORD) are
# already unset in up.sh before singularity-compose starts the instance, so
# they don't leak into neo4j.conf.  Nothing to do here; just wait below.
echo "Neo4j starting via container entrypoint (waiting for bolt port)..."

# Wait for postgres to be ready
echo "Waiting for postgres to be ready..."
until SINGULARITYENV_PGPORT="${POSTGRES_PORT}" singularity exec instance://postgres1 psql -h /var/run/postgresql -p "${POSTGRES_PORT}" -U postgres -c "SELECT 1" postgres >/dev/null 2>&1; do
  echo "Postgres is unavailable - sleeping"
  sleep 2
done

# Wait for redis to be ready
echo "Waiting for redis to be ready..."
_redis_wait=0
until singularity exec instance://redis1 redis-cli -p "${REDIS_PORT}" ping 2>/dev/null | grep -q PONG; do
  echo "Redis is unavailable - sleeping"
  sleep 2
  _redis_wait=$((_redis_wait + 2))
  if [ "${_redis_wait}" -ge 60 ]; then
    echo "ERROR: Redis did not become ready after 60s. Check singularity instance logs."
    exit 1
  fi
done
echo "Redis is up"

echo "Postgres is up - applying database migrations"

# Create momentum database if it doesn't exist.
# Postgres data is persistent across CI runs (singularity/potpie-data/postgres/).
# On a fresh-start path (down.sh + up.sh) the container restarts but the data
# directory is preserved, so momentum may already exist.  If the SELECT existence
# check returns nothing (timing/socket issue right after restart) and CREATE
# DATABASE is attempted against an already-existing DB, psql exits non-zero and
# set -e would abort the script.  || true makes "already exists" non-fatal.
echo "Ensuring database exists..."
singularity exec instance://postgres1 psql -h /var/run/postgresql -p "${POSTGRES_PORT}" -U postgres -tc \
  "SELECT 1 FROM pg_database WHERE datname = 'momentum'" 2>/dev/null | grep -q 1 || \
  singularity exec instance://postgres1 psql -h /var/run/postgresql -p "${POSTGRES_PORT}" -U postgres -c "CREATE DATABASE momentum" 2>/dev/null || true

# Disable GSSAPI/Kerberos in postgres connection (not supported on this host)
if [ -n "$POSTGRES_SERVER" ] && [[ "$POSTGRES_SERVER" != *"gssencmode"* ]]; then
    if [[ "$POSTGRES_SERVER" == *"?"* ]]; then
        export POSTGRES_SERVER="${POSTGRES_SERVER}&gssencmode=disable"
    else
        export POSTGRES_SERVER="${POSTGRES_SERVER}?gssencmode=disable"
    fi
fi

# Ensure uv is available
if ! command -v uv >/dev/null 2>&1; then
    echo "Error: uv command not found. Install uv from https://docs.astral.sh/uv/getting-started/ before running this script."
    exit 1
fi

# Create virtual environment if it doesn't exist
if [ ! -d ".venv" ]; then
    echo "Creating virtual environment..."
    uv venv --python 3.13
fi

# Synchronize and create the managed virtual environment if needed.
# --all-groups ensures both the 'dev' (pytest, linters) and 'cli' (click, rich,
# pyyaml) dependency groups are present after this single reconcile step.
# Without --all-groups a later 'uv sync --group cli' would prune 'dev' packages,
# breaking pytest for integration-test steps that follow in CI.
echo "Syncing Python environment with uv..."
if ! uv sync --all-groups; then
  echo "Error: Failed to synchronize Python dependencies"
  exit 1
fi

# cryptography ships several Linux wheels (manylinux2014 vs 2_28 / 2_34).  If .venv lives on NFS
# and was populated on a newer glibc host, imports here can fail with GLIBC_2.33 not found — reinstall
# selects the wheel for *this* machine.
_venv_py="${PWD}/.venv/bin/python"
if ! "$_venv_py" -c "from cryptography.hazmat.bindings import _rust" 2>/dev/null; then
  echo "cryptography native module failed to load on this host (often wrong wheel from another machine)."
  echo "Reinstalling cryptography for this platform..."
  uv sync --reinstall-package cryptography || true
  if ! "$_venv_py" -c "from cryptography.hazmat.bindings import _rust" 2>/dev/null; then
    echo "ERROR: cryptography still incompatible with this system's glibc."
    echo "From repo root on THIS host run:"
    echo "  uv sync --reinstall-package cryptography"
    echo "If that fails, force a local build (slow):"
    echo "  UV_NO_BINARY_PACKAGE=cryptography uv sync --reinstall-package cryptography"
    exit 1
  fi
fi

# Install gVisor (optional, for command isolation)
echo "Installing gVisor (optional, for command isolation)..."
if python scripts/install_gvisor.py 2>/dev/null; then
  echo "gVisor installed successfully"
else
  echo "Note: gVisor installation skipped or failed (this is optional)"
fi

# Apply database migrations within the uv-managed environment
source .venv/bin/activate

alembic upgrade heads

# Wait for neo4j to be ready BEFORE starting the application.
# The app requires neo4j at startup; starting gunicorn before neo4j is ready
# causes startup errors and the extension to never see a healthy API.
#
# Phase 1: fast TCP check until the bolt port opens (no JVM spawn per tick).
# Phase 2: cypher-shell auth check once the port accepts connections.
echo "Waiting for neo4j to be ready..."
NEO4J_BOLT_PORT="${SNG_NEO4J_BOLT_PORT:-7687}"
NEO4J_PASSWORD="${NEO4J_PASSWORD:-mysecretpassword}"
until (echo >/dev/tcp/127.0.0.1/${NEO4J_BOLT_PORT}) >/dev/null 2>&1; do
  echo "Neo4j is unavailable - sleeping"
  sleep 3
done
# Port is open — now verify auth is accepted (bolt handshake can still lag)
NEO4J_WAIT_MAX=300  # seconds (APOC plugin loading can take 2-3 min)
NEO4J_WAITED=0
until singularity exec instance://neo4j1 cypher-shell --uri "bolt://localhost:${NEO4J_BOLT_PORT}" -u neo4j -p "${NEO4J_PASSWORD}" "RETURN 1" >/dev/null 2>&1; do
  echo "Neo4j port open but auth not ready - sleeping"
  sleep 3
  NEO4J_WAITED=$((NEO4J_WAITED + 3))
  if [ "$NEO4J_WAITED" -ge "$NEO4J_WAIT_MAX" ]; then
    echo "ERROR: Neo4j did not become ready after ${NEO4J_WAIT_MAX}s."
    echo "Check Neo4j logs with: singularity exec instance://neo4j1 cat /var/lib/neo4j/logs/neo4j.log"
    exit 1
  fi
done
echo "Neo4j is up"

echo "Starting momentum application..."
gunicorn --worker-class uvicorn.workers.UvicornWorker --workers 1 --timeout 1800 --bind 0.0.0.0:${API_PORT} --log-level debug app.main:app &
GUNICORN_PID=$!

echo "Starting Celery worker..."
celery -A app.celery.celery_app worker --loglevel=debug -Q "${CELERY_QUEUE_NAME}_process_repository,${CELERY_QUEUE_NAME}_agent_tasks" -E --concurrency=1 --pool=solo &
CELERY_PID=$!

echo "Starting Phoenix tracing server on port ${PHOENIX_PORT} (gRPC: ${PHOENIX_GRPC_PORT})..."
PHOENIX_PORT="${PHOENIX_PORT}" PHOENIX_GRPC_PORT="${PHOENIX_GRPC_PORT}" .venv/bin/phoenix serve &
PHOENIX_PID=$!

# ── Register PIDs with Discovery Server ───────────────────────────────────────
# Now that Gunicorn and Celery are running the Discovery Server can track them
# for automatic cleanup on TTL expiry.

# Start heartbeat loop in background (sends POST /heartbeat every 30 s).
# The loop exits automatically when the Discovery Server stops responding.
(while true; do
    sleep 30
    curl -sf -X POST \
        "http://127.0.0.1:${DISCOVERY_PORT}/session/${SESSION_KEY}/heartbeat" \
        >/dev/null 2>&1 || break
done) &
HEARTBEAT_PID=$!

curl -sf -X POST "http://127.0.0.1:${DISCOVERY_PORT}/session/${SESSION_KEY}/register" \
    -H "Content-Type: application/json" \
    -d "{\"pids\": {\"gunicorn\": ${GUNICORN_PID}, \"celery\": ${CELERY_PID}, \"heartbeat\": ${HEARTBEAT_PID}, \"phoenix\": ${PHOENIX_PID}}}" \
    >/dev/null 2>&1 || echo "Warning: could not register PIDs with Discovery Server (non-fatal)"

# Poll the API health endpoint until the server is accepting requests.
# Only then do we print "Potpie is running!" and exit with 0, so the VS Code
# extension's runScript promise resolves and the tree switches to 'ready'.
echo "Waiting for API to be healthy..."
# On a cold start the gunicorn worker runs startup_event() which seeds the
# system-prompt DB table for every agent (~15 agents × DB write).  This can
# take 3-4 minutes on a fresh Postgres instance on NFS.  Allow up to 5 minutes
# so CI doesn't silently skip this check and run tests against a dead API.
API_WAIT_MAX=${API_WAIT_MAX:-300}
API_WAITED=0
until curl -sf http://localhost:${API_PORT}/health >/dev/null 2>&1; do
  sleep 2
  API_WAITED=$((API_WAITED + 2))
  if [ "$API_WAITED" -ge "$API_WAIT_MAX" ]; then
    echo "ERROR: API did not become healthy after ${API_WAIT_MAX}s."
    exit 1
  fi
done

echo "Potpie is running!"

# ── (Re)start the Next.js UI dev server ────────────────────────────────────
# NEXT_PUBLIC_* vars are baked into the client bundle at server startup time.
# Because the API port just changed (fresh start), the running dev server (if
# any) still has the old port in its bundle.  Kill it and start a new one so
# the browser picks up the correct API URLs immediately.
if [ -d "potpie-ui" ]; then
    UI_PID_FILE="${SESSION_DIR}/${SESSION_KEY}.ui.pid"
    UI_LOG_FILE="${SESSION_DIR}/ui-dev.log"

    # Kill any previously tracked UI dev server.
    if [ -f "$UI_PID_FILE" ]; then
        _old_ui_pid=$(cat "$UI_PID_FILE" 2>/dev/null || true)
        if [ -n "$_old_ui_pid" ] && kill -0 "$_old_ui_pid" 2>/dev/null; then
            kill "$_old_ui_pid" 2>/dev/null || true
            echo "[start.sh] Stopped previous Next.js UI dev server (PID ${_old_ui_pid})."
        fi
        rm -f "$UI_PID_FILE"
    fi

    # Detect package manager.
    if command -v pnpm >/dev/null 2>&1; then
        _UI_PM="pnpm"
    elif command -v npm >/dev/null 2>&1; then
        _UI_PM="npm"
    else
        echo "[start.sh] Warning: pnpm/npm not found — skipping UI dev server start."
        _UI_PM=""
    fi

    if [ -n "$_UI_PM" ]; then
        (cd potpie-ui && $_UI_PM run dev >> "$UI_LOG_FILE" 2>&1) &
        _UI_PID=$!
        echo "$_UI_PID" > "$UI_PID_FILE"
        echo "[start.sh] Next.js UI dev server started (PID ${_UI_PID})."
        echo "  UI logs : $UI_LOG_FILE"
        echo "  Open    : http://localhost:3000"
    fi
fi
