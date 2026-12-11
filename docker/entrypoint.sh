#!/bin/sh
# Run as PUID:PGID (Unraid default 99:100 = nobody:users) so files Curatarr writes
# later (subtitles, converted media) get the same owner as the rest of the library.
set -e
mkdir -p /config
if [ "$(id -u)" = "0" ]; then
  chown -R "${PUID}:${PGID}" /config
  exec setpriv --reuid="${PUID}" --regid="${PGID}" --clear-groups "$@"
fi
exec "$@"
