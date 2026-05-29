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
    # Pin to LTS instead of 'node' (latest) — lerna v6 is not tested against
    # current Node.js releases and fails bootstrap on Node.js v26.
    nvm install --lts
    nvm use --lts
    export PATH="${NVM_BIN}:${PATH}"
    hash -r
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

# ── Per-workspace port allocation via ports-allocator ───────────────────────
# ports-allocator allocates ports keyed by (service, workspace, machine-id).
# Session files live in ~/.ports-allocator/ — NFS-safe because the machine-id is
# encoded in the filename, so each (user, machine) pair has its own file even
# on a shared home directory.
#
# Allocation is idempotent: calling allocate() for a service already assigned a
# live port returns the same port without touching anything else.
# Stale sessions (dead PIDs / closed ports) are cleaned up automatically.

WORKSPACE="${PWD}"
SESSION_DIR="${PWD}/.potpie-sessions"   # kept for UI PID files (stop.sh uses this)
POTPIE_USER="${USER:-$(id -un)}"
mkdir -p "$SESSION_DIR"

# Parse flags.
POTPIE_FORCE=0
for _arg in "$@"; do [ "$_arg" = "--force" ] && POTPIE_FORCE=1; done

# Probe whether a TCP port is accepting connections on localhost.
_port_open() { (echo >/dev/tcp/127.0.0.1/$1) >/dev/null 2>&1; }

# Allocate (or retrieve) a port for every service in this workspace.
echo "Allocating ports for workspace: ${WORKSPACE} ..."
_PORTS=$(uv run python -c "
import json, sys
try:
    from ports_allocator import PortManager
except ImportError:
    print('ERROR: ports-allocator not installed. Run: uv sync', file=sys.stderr)
    sys.exit(1)
pm = PortManager()
w = '${WORKSPACE}'
services = ['postgres', 'redis', 'neo4j_bolt', 'neo4j_http', 'api', 'phoenix', 'phoenix_grpc']
ports = {svc: pm.allocate(svc, workspace=w) for svc in services}
print(json.dumps(ports))
") || { echo "ERROR: port allocation failed"; exit 1; }

POSTGRES_PORT=$(python3        -c "import json,sys; print(json.loads(sys.argv[1])['postgres'])"        "$_PORTS")
REDIS_PORT=$(python3           -c "import json,sys; print(json.loads(sys.argv[1])['redis'])"           "$_PORTS")
SNG_NEO4J_BOLT_PORT=$(python3  -c "import json,sys; print(json.loads(sys.argv[1])['neo4j_bolt'])"      "$_PORTS")
SNG_NEO4J_HTTP_PORT=$(python3  -c "import json,sys; print(json.loads(sys.argv[1])['neo4j_http'])"      "$_PORTS")
API_PORT=$(python3             -c "import json,sys; print(json.loads(sys.argv[1])['api'])"             "$_PORTS")
PHOENIX_PORT=$(python3         -c "import json,sys; print(json.loads(sys.argv[1])['phoenix'])"         "$_PORTS")
PHOENIX_GRPC_PORT=$(python3    -c "import json,sys; print(json.loads(sys.argv[1])['phoenix_grpc'])"    "$_PORTS")

# Build connection-string URLs from the allocated port numbers.
POSTGRES_PASSWORD="${POSTGRES_PASSWORD:-mysecretpassword}"
POSTGRES_SERVER="postgresql://postgres:${POSTGRES_PASSWORD}@localhost:${POSTGRES_PORT}/momentum?gssencmode=disable"
NEO4J_URI="bolt://127.0.0.1:${SNG_NEO4J_BOLT_PORT}"
REDIS_URL="redis://127.0.0.1:${REDIS_PORT}/0"
REDISPORT="${REDIS_PORT}"

echo "Allocated ports for ${WORKSPACE}:"
echo "  postgres:     ${POSTGRES_PORT}"
echo "  redis:        ${REDIS_PORT}"
echo "  neo4j bolt:   ${SNG_NEO4J_BOLT_PORT}"
echo "  neo4j http:   ${SNG_NEO4J_HTTP_PORT}"
echo "  api:          ${API_PORT}"
echo "  phoenix:      ${PHOENIX_PORT}"
echo "  phoenix grpc: ${PHOENIX_GRPC_PORT}"

# ── Update .env with the allocated ports ─────────────────────────────────────
# This runs for BOTH the "reuse" and "fresh start" paths so that any tool or
# script that reads .env directly (e.g. potpie_cli.py via load_dotenv) always
# sees the correct, current port numbers without needing to query the server.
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

# ── Check if all services are already healthy (reuse) ────────────────────────
# ports-allocator allocate() is idempotent: if the same ports were already
# allocated for this workspace they are returned unchanged.  Verify the
# services actually respond before skipping the full startup sequence.
if _port_open "$POSTGRES_PORT" && _port_open "$REDIS_PORT" && \
   _port_open "$SNG_NEO4J_BOLT_PORT" && \
   _port_open "$PHOENIX_PORT" && \
   curl -sf "http://localhost:${API_PORT}/health" >/dev/null 2>&1; then
    echo "Potpie backend is already running and healthy — reusing."
    export POSTGRES_SERVER NEO4J_URI REDISPORT REDIS_URL API_PORT
    echo "Potpie is running!"
    exit 0
fi

# Services are not responding → start fresh.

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
gunicorn --worker-class uvicorn.workers.UvicornWorker --workers 1 --timeout 1800 --bind 0.0.0.0:${API_PORT} --log-level debug app.main:app >> "${SESSION_DIR}/${POTPIE_USER}.gunicorn.log" 2>&1 &
GUNICORN_PID=$!
echo "$GUNICORN_PID" > "${SESSION_DIR}/${POTPIE_USER}.gunicorn.pid"

echo "Starting Celery worker..."
celery -A app.celery.celery_app worker --loglevel=debug -Q "${CELERY_QUEUE_NAME}_process_repository,${CELERY_QUEUE_NAME}_agent_tasks" -E --concurrency=1 --pool=solo >> "${SESSION_DIR}/${POTPIE_USER}.celery.log" 2>&1 &
CELERY_PID=$!
echo "$CELERY_PID" > "${SESSION_DIR}/${POTPIE_USER}.celery.pid"

echo "Starting Phoenix tracing server on port ${PHOENIX_PORT} (gRPC: ${PHOENIX_GRPC_PORT})..."
# Use a per-user working directory so multiple users on the same machine don't
# collide on the shared /tmp/.arize-phoenix directory (PermissionError: [Errno 13]).
PHOENIX_PORT="${PHOENIX_PORT}" PHOENIX_GRPC_PORT="${PHOENIX_GRPC_PORT}" \
  PHOENIX_WORKING_DIR="/tmp/.arize-phoenix-${POTPIE_USER}" \
  .venv/bin/phoenix serve &
PHOENIX_PID=$!
echo "$PHOENIX_PID" > "${SESSION_DIR}/${POTPIE_USER}.phoenix.pid"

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

# ── (Re)start the Next.js UI dev server ────────────────────────────────────
# NEXT_PUBLIC_* vars are baked into the client bundle at server startup time.
# Because the API port just changed (fresh start), the running dev server (if
# any) still has the old port in its bundle.  Kill it and start a new one so
# the browser picks up the correct API URLs immediately.
if [ -d "potpie-ui" ]; then
    UI_PID_FILE="${SESSION_DIR}/${POTPIE_USER}.ui.pid"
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

echo "Potpie is running!"
