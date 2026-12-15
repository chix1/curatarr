#!/bin/sh
# Run as PUID:PGID (Unraid default 99:100 = nobody:users) so files Curatarr writes
# later (subtitles, converted media) get the same owner as the rest of the library.
# With a GPU passed in (--device=/dev/dri), the user also joins the group that owns the
# GPU's device files, or it couldn't open them.
set -e
mkdir -p /config
if [ "$(id -u)" = "0" ]; then
  chown -R "${PUID}:${PGID}" /config
  GPU_GROUPS=""
  for dev in /dev/dri/renderD* /dev/dri/card*; do
    [ -e "$dev" ] || continue
    gid=$(stat -c %g "$dev")
    case ",${GPU_GROUPS}," in *",${gid},"*) ;; *) GPU_GROUPS="${GPU_GROUPS:+${GPU_GROUPS},}${gid}" ;; esac
  done
  if [ -n "$GPU_GROUPS" ]; then
    exec setpriv --reuid="${PUID}" --regid="${PGID}" --groups="${GPU_GROUPS}" "$@"
  fi
  exec setpriv --reuid="${PUID}" --regid="${PGID}" --clear-groups "$@"
fi
exec "$@"
