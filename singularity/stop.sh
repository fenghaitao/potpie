#!/bin/bash
set -e

# Run from project root
cd "$(dirname "$0")/.."

POTPIE_USER="${USER:-$(id -un)}"
SESSION_DIR="${PWD}/.potpie-sessions"

# Parse flags.
POTPIE_FORCE=0
for _arg in "$@"; do [ "$_arg" = "--force" ] && POTPIE_FORCE=1; done

if [ "$POTPIE_FORCE" -eq 1 ]; then
    # --force: release ALL port sessions for this user+machine and stop all services.
    echo "Force-stopping ALL Potpie sessions for '${POTPIE_USER}'..."

    uv run python -c "
from ports_allocator import PortManager
pm = PortManager()
count = pm.stop_all()
print(f'  Released {count} port session(s).')
" 2>/dev/null || true

    # Kill application processes before stopping services.
    # We use pgrep/pkill by command-line pattern (not PID) as the ground truth.
    # PID files can be unreliable if the process re-execs itself after startup.
    _stop_app_process() {
        local name="$1" pid_file="$2" pattern="$3"
        # Best-effort SIGTERM via stored PID.
        if [ -f "$pid_file" ]; then
            local pid
            pid=$(cat "$pid_file" 2>/dev/null | tr -d '[:space:]' || true)
            [ -n "$pid" ] && kill "$pid" 2>/dev/null || true
            rm -f "$pid_file"
        fi
        # Wait up to 10 s for the process to actually disappear, verified by pgrep.
        local i=0
        while pgrep -u "${POTPIE_USER}" -f "$pattern" >/dev/null 2>&1 && [ $i -lt 10 ]; do
            sleep 1; i=$((i + 1))
        done
        # If still alive, force-kill by pattern.
        if pgrep -u "${POTPIE_USER}" -f "$pattern" >/dev/null 2>&1; then
            pkill -9 -u "${POTPIE_USER}" -f "$pattern" 2>/dev/null || true
            echo "  Force-killed ${name} (by pattern)."
        else
            echo "  Stopped ${name}."
        fi
    }
    _stop_app_process "gunicorn" "${SESSION_DIR}/${POTPIE_USER}.gunicorn.pid" "gunicorn.*app\.main:app"
    _stop_app_process "celery"   "${SESSION_DIR}/${POTPIE_USER}.celery.pid"   "celery.*app\.celery\.celery_app.*worker"
    _stop_app_process "phoenix"  "${SESSION_DIR}/${POTPIE_USER}.phoenix.pid"  "bin/phoenix serve"

    echo "Stopping Singularity services on this machine..."
    bash singularity/down.sh

    echo "Removing neo4j store_lock file(s)..."
    find singularity/potpie-data/neo4j/data -name "store_lock" -delete 2>/dev/null \
        && echo "  store_lock(s) removed." || echo "  no store_lock files found."

    # Kill any tracked UI dev servers for this user.
    for _ui_pid_file in "${SESSION_DIR}/"*".ui.pid"; do
        [ -f "$_ui_pid_file" ] || continue
        _ui_pid=$(cat "$_ui_pid_file" 2>/dev/null || true)
        if [ -n "$_ui_pid" ] && kill -0 "$_ui_pid" 2>/dev/null; then
            kill "$_ui_pid" 2>/dev/null || true
            echo "  Stopped Next.js UI dev server (PID ${_ui_pid}) from ${_ui_pid_file}."
        fi
        rm -f "$_ui_pid_file"
    done

    echo "Force-stop complete for '${POTPIE_USER}'."
    exit 0
fi

echo "Stopping Potpie services for workspace: ${PWD} ..."

# ── Kill application processes (gunicorn, celery, phoenix) ──────────────────
# Must happen BEFORE Singularity services stop: if redis disappears while
# celery is alive it enters a 100-retry reconnect loop.
# Uses pgrep/pkill by command-line pattern as the ground truth — immune to
# PID mismatches that can occur if the process re-execs after startup.
_stop_app_process() {
    local name="$1" pid_file="$2" pattern="$3"
    if [ -f "$pid_file" ]; then
        local pid
        pid=$(cat "$pid_file" 2>/dev/null | tr -d '[:space:]' || true)
        [ -n "$pid" ] && kill "$pid" 2>/dev/null || true
        rm -f "$pid_file"
    fi
    local i=0
    while pgrep -u "${POTPIE_USER}" -f "$pattern" >/dev/null 2>&1 && [ $i -lt 10 ]; do
        sleep 1; i=$((i + 1))
    done
    if pgrep -u "${POTPIE_USER}" -f "$pattern" >/dev/null 2>&1; then
        pkill -9 -u "${POTPIE_USER}" -f "$pattern" 2>/dev/null || true
        echo "  Force-killed ${name} (by pattern)."
    else
        echo "  Stopped ${name}."
    fi
}
_stop_app_process "gunicorn" "${SESSION_DIR}/${POTPIE_USER}.gunicorn.pid" "gunicorn.*app\.main:app"
_stop_app_process "celery"   "${SESSION_DIR}/${POTPIE_USER}.celery.pid"   "celery.*app\.celery\.celery_app.*worker"
_stop_app_process "phoenix"  "${SESSION_DIR}/${POTPIE_USER}.phoenix.pid"  "bin/phoenix serve"

# ── Release port sessions for this workspace via ports-allocator ─────────────
echo "Releasing port sessions for this workspace..."
uv run python -c "
from ports_allocator import PortManager
pm = PortManager()
count = pm.stop(workspace='${PWD}')
print(f'  Released {count} service port(s).')
" 2>/dev/null || echo "  (ports-allocator not available or no sessions to release)"

# Stop Singularity services.
echo "Stopping Singularity services..."
bash singularity/down.sh

# ── Stop the Next.js UI dev server if we started it ─────────────────────────
UI_PID_FILE="${SESSION_DIR}/${POTPIE_USER}.ui.pid"
if [ -f "$UI_PID_FILE" ]; then
    _ui_pid=$(cat "$UI_PID_FILE" 2>/dev/null || true)
    if [ -n "$_ui_pid" ] && kill -0 "$_ui_pid" 2>/dev/null; then
        kill "$_ui_pid" 2>/dev/null || true
        echo "Stopped Next.js UI dev server (PID ${_ui_pid})."
    fi
    rm -f "$UI_PID_FILE"
fi

echo "All Potpie services have been stopped successfully!"

