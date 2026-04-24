#!/usr/bin/env bash
# singularity/export-ports.sh
#
# Print export statements for all Potpie service ports and connection strings.
# Intended to be eval'd in a shell or CI step:
#
#   eval "$(bash singularity/export-ports.sh)"
#
# Environment:
#   WORKSPACE          Path passed to ports-allocator (default: $PWD).
#   POSTGRES_PASSWORD  Used to build POSTGRES_SERVER (default: mysecretpassword).
#   POSTGRES_DB        Database name (default: potpie).
#
# Prints export lines to stdout.  Diagnostic port summary is on stderr.

WORKSPACE="${WORKSPACE:-$PWD}"
PG_PASS="${POSTGRES_PASSWORD:-mysecretpassword}"
PG_DB="${POSTGRES_DB:-potpie}"

_pm() {
  uv run python -c \
    "from ports_allocator import PortManager; print(PortManager().get('$1', workspace='${WORKSPACE}'))" \
    2>/dev/null || true
}

PG_PORT=$(_pm postgres)
REDIS_PORT=$(_pm redis)
BOLT_PORT=$(_pm neo4j_bolt)
API_PORT=$(_pm api)

if [ -z "$PG_PORT" ] || [ -z "$REDIS_PORT" ] || [ -z "$BOLT_PORT" ] || [ -z "$API_PORT" ]; then
  echo "export-ports: no active ports-allocator session found for workspace '${WORKSPACE}'." >&2
  exit 1
fi

echo >&2 "Integration test ports — postgres: ${PG_PORT}, redis: ${REDIS_PORT}, neo4j_bolt: ${BOLT_PORT}, api: ${API_PORT}"

echo "export API_PORT=${API_PORT}"
echo "export POSTGRES_SERVER=\"postgresql://${POSTGRES_USER:-postgres}:${PG_PASS}@127.0.0.1:${PG_PORT}/${PG_DB}\""
echo "export REDIS_URL=\"redis://127.0.0.1:${REDIS_PORT}/0\""
echo "export NEO4J_URI=\"bolt://127.0.0.1:${BOLT_PORT}\""
