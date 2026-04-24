#!/usr/bin/env bash
# singularity/backup-logfire.sh
#
# Back up pydantic-deep/logfire session data to CI_LOGFIRE_BACKUP_PATH.
# No-ops quietly when logfire is disabled or no sessions exist.
#
# Environment (all optional):
#   CI_LOGFIRE_ENABLED     Set to "true" to enable backup.
#   CI_LOGFIRE_BACKUP_PATH Destination root directory.
#   GITHUB_WORKFLOW        Used to build the destination subdirectory name.
#   GITHUB_RUN_ID          Used to build the destination subdirectory name.
#   GITHUB_SHA             Used to build the destination subdirectory name.

if [ "${CI_LOGFIRE_ENABLED}" != "true" ] || [ -z "${CI_LOGFIRE_BACKUP_PATH}" ]; then
  echo "Logfire backup skipped (CI_LOGFIRE_ENABLED=${CI_LOGFIRE_ENABLED})."
  exit 0
fi

TIMESTAMP=$(date +%Y%m%d_%H%M%S)
SHA_SHORT="${GITHUB_SHA:0:8}"
WORKFLOW_SAFE=$(echo "${GITHUB_WORKFLOW}" | tr ' /' '-' | tr -cd '[:alnum:]_-')
DEST="${CI_LOGFIRE_BACKUP_PATH}/${WORKFLOW_SAFE}_${GITHUB_RUN_ID}_${SHA_SHORT}_${TIMESTAMP}"
mkdir -p "$DEST"

if [ -d .pydantic-deep/sessions ] && [ "$(ls -A .pydantic-deep/sessions 2>/dev/null)" ]; then
  cp -r .pydantic-deep/sessions/. "$DEST/"
  SESSION_COUNT=$(ls .pydantic-deep/sessions | wc -l)
  echo "Logfire sessions backed up to $DEST (${SESSION_COUNT} session(s))."
  echo ""
  echo "--- To view traces in Phoenix ---"
  echo "1. Ensure backend services are running:"
  echo "     make start"
  echo "2. Upload each session (replace <session_id> with a directory name from $DEST):"
  for _s in .pydantic-deep/sessions/*/; do
    _sid=$(basename "$_s")
    echo "     pydantic-deep traces upload ${_sid} --dir ${DEST}"
  done
  echo "3. Check the PHOENIX_PORT in .env, then open in your browser:"
  echo "     http://localhost:<PHOENIX_PORT>"
  echo "--------------------------------"
else
  echo "No sessions found to back up."
fi
