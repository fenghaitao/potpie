#!/bin/bash
SINGULARITY_COMPOSE="$(cd "$(dirname "$0")" && pwd)/singularity-compose/.venv/bin/singularity-compose"

cd "$(dirname "$0")"

# ── Gracefully stop postgres before the instance is killed ───────────────────
# singularity instance stop sends SIGTERM to the instance wrapper process but
# does not reliably propagate to postgres child processes.  The postgres master
# can escape as an orphan and keep its port open (often the default :5432 if
# POSTGRES_PORT was not exported).  pg_ctl stop ensures a clean shutdown before
# the instance is torn down.
if singularity instance list 2>/dev/null | grep -q postgres1; then
    singularity exec instance://postgres1 \
        pg_ctl -D /var/lib/postgresql/data stop -m fast 2>/dev/null || true
fi

$SINGULARITY_COMPOSE down "$@"

# ── Kill any orphaned postgres that survived instance stop ────────────────────
# Read the PID from postmaster.pid (recorded by postgres at startup) and kill
# it if still alive.  This is a safety net for the case where pg_ctl stop
# above was not enough (e.g. postgres crashed or the instance was already dead).
POSTMASTER_PID_FILE="potpie-data/postgres/postmaster.pid"
if [ -f "$POSTMASTER_PID_FILE" ]; then
    _pg_pid=$(head -1 "$POSTMASTER_PID_FILE" 2>/dev/null || true)
    if [ -n "$_pg_pid" ] && kill -0 "$_pg_pid" 2>/dev/null; then
        echo "Killing orphaned postgres process (PID ${_pg_pid})..."
        kill "$_pg_pid" 2>/dev/null || true
        # Give it 3 s to exit, then SIGKILL.
        for _i in 1 2 3; do
            sleep 1
            kill -0 "$_pg_pid" 2>/dev/null || break
        done
        kill -9 "$_pg_pid" 2>/dev/null || true
    fi
    rm -f "$POSTMASTER_PID_FILE"
fi

# Remove stale socket lock files so the next start does not trip over them.
rm -f potpie-data/run/postgresql/.s.PGSQL.*.lock \
      potpie-data/run/postgresql/.s.PGSQL.*
