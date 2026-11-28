#!/bin/sh
set -e

# Headed Chrome needs a display a virtual one is started once and shared by `docker compose exec` calls.
# A container restart keeps /tmp, so check that the Xvfb owning the lock is alive, not that its socket exists.
if [ "${RRED_FETCH__HEADLESS}" != "true" ]; then
  pid=$(tr -d ' ' 2>/dev/null < /tmp/.X99-lock || true)
  if [ -z "$pid" ] || ! kill -0 "$pid" 2>/dev/null; then
    rm -f /tmp/.X99-lock /tmp/.X11-unix/X99
    Xvfb :99 -screen 0 1920x1080x24 -nolisten tcp >/dev/null 2>&1 &
    sleep 1
  fi
fi

exec rred "$@"
