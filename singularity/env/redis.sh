#!/bin/bash
export LC_ALL=C
export REDIS_PORT=${REDIS_PORT:-6379}
# Write redis-runtime.conf only if it does not already exist.
# up.sh writes the file from the host with the correct dynamic port before
# the instance starts; we must not overwrite it here with the default 6379.
if [ ! -f /data/redis-runtime.conf ]; then

    printf "port %s\ndir /data\nsave \"\"\nstop-writes-on-bgsave-error no\n" "$REDIS_PORT" > /data/redis-runtime.conf
fi
