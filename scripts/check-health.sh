#!/usr/bin/env bash
# singularity/check-health.sh
#
# Check whether all Potpie backend services are healthy.
# Usage:  bash singularity/check-health.sh [--phoenix] [--api-retries N] [--phoenix-retries N]
#
# Options:
#   --phoenix            Also check the Phoenix observability service.
#   --api-retries N      Retry the API /health check up to N times with 3s
#                        between attempts (default: 3).
#   --phoenix-retries N  Retry the Phoenix HTTP check up to N times with 3s
#                        between attempts (default: 3).
#
# Environment:
#   WORKSPACE   Path passed to ports-allocator (default: $PWD).
#
# Exit codes:
#   0  All checked services are healthy.
#   1  One or more services are unhealthy or no session is active.
#   2  Bad argument.

CHECK_PHOENIX=false
API_RETRIES=3
PHOENIX_RETRIES=3

while [[ $# -gt 0 ]]; do
  case "$1" in
    --phoenix)          CHECK_PHOENIX=true; shift ;;
    --api-retries)      API_RETRIES="$2"; shift 2 ;;
    --phoenix-retries)  PHOENIX_RETRIES="$2"; shift 2 ;;
    *) echo "check-health.sh: unknown option '$1'" >&2; exit 2 ;;
  esac
done

WORKSPACE="${WORKSPACE:-$PWD}"

_port_open() { (echo >/dev/tcp/127.0.0.1/"$1") >/dev/null 2>&1; }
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
  echo "check-health: no active ports-allocator session found for workspace '${WORKSPACE}'."
  exit 1
fi

PG_OK=false; REDIS_OK=false; NEO4J_OK=false; API_OK=false
_port_open "${PG_PORT}"    && PG_OK=true    || true
_port_open "${REDIS_PORT}" && REDIS_OK=true || true
_port_open "${BOLT_PORT}"  && NEO4J_OK=true || true

for _i in $(seq 1 "${API_RETRIES}"); do
  if curl -sf "http://127.0.0.1:${API_PORT}/health" >/dev/null 2>&1; then
    API_OK=true; break
  fi
  echo "  API not ready yet (attempt ${_i}/${API_RETRIES}) — waiting 3s..."
  [ "${_i}" -lt "${API_RETRIES}" ] && sleep 3
done

echo "Backend service health (workspace: ${WORKSPACE}):"
printf "  %-12s port %-6s : %s\n" "postgres"   "${PG_PORT}"    "${PG_OK}"
printf "  %-12s port %-6s : %s\n" "redis"       "${REDIS_PORT}" "${REDIS_OK}"
printf "  %-12s port %-6s : %s\n" "neo4j_bolt"  "${BOLT_PORT}"  "${NEO4J_OK}"
printf "  %-12s port %-6s : %s\n" "api"         "${API_PORT}"   "${API_OK}"

ALL_OK=true
$PG_OK    || ALL_OK=false
$REDIS_OK || ALL_OK=false
$NEO4J_OK || ALL_OK=false
$API_OK   || ALL_OK=false

if $CHECK_PHOENIX; then
  PHOENIX_PORT=$(_pm phoenix)
  PHOENIX_OK=false
  if [ -n "$PHOENIX_PORT" ]; then
    for _i in $(seq 1 "${PHOENIX_RETRIES}"); do
      if curl -sf "http://127.0.0.1:${PHOENIX_PORT}/" >/dev/null 2>&1; then
        PHOENIX_OK=true; break
      fi
      echo "  Phoenix not ready yet (attempt ${_i}/${PHOENIX_RETRIES}) — waiting 3s..."
      [ "${_i}" -lt "${PHOENIX_RETRIES}" ] && sleep 3
    done
    printf "  %-12s port %-6s : %s\n" "phoenix" "${PHOENIX_PORT}" "${PHOENIX_OK}"
    $PHOENIX_OK || ALL_OK=false
  else
    echo "  phoenix      : not allocated — unhealthy"
    ALL_OK=false
  fi
fi

if $ALL_OK; then
  echo "All checked services are healthy."
  exit 0
else
  echo "One or more services are unhealthy."
  exit 1
fi
