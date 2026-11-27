#!/bin/sh
set -e

# Headed Chrome needs a display a virtual one is started once and shared by `docker compose exec` calls.
if [ "${RRED_FETCH__HEADLESS}" != "true" ] && ! [ -e /tmp/.X11-unix/X99 ]; then
  rm -f /tmp/.X99-lock
  Xvfb :99 -screen 0 1920x1080x24 -nolisten tcp >/dev/null 2>&1 &
  sleep 1
fi

exec rred "$@"
