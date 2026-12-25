#!/bin/bash
set -euo pipefail
umask 077
# Host lookup occurs before the chroot's sanitized inner environment exists.
# The coordinator excludes sbin from its PATH; use only system directories.
resolve_host_chroot() (
    # Subshell: leave the previously successful unshare/mount/ip lookup unchanged.
    export PATH=/usr/sbin:/usr/bin:/sbin:/bin
    local found
    found=$(type -P chroot) || return 1
    found=$(realpath -e -- "$found") || return 1
    case "$found" in
        /usr/sbin/chroot|/usr/bin/chroot|/sbin/chroot|/bin/chroot) printf '%s\n' "$found" ;;
        *) return 1 ;;
    esac
)
trusted_root_mode() {
    [[ "$1" == 0 && "$2" =~ ^[0-7]{3,4}$ ]] && (( (8#$2 & 8#7022) == 0 ))
}
# Validate the actual ordinary host's binary and directory chain before
# entering the mapped user namespace (host UID 0 is not mapped there).
test "$(id -u)" -gt 0
if ! O_CHROOT=$(resolve_host_chroot); then
    printf 'trusted host chroot not found in system PATH\n' >&2
    exit 127
fi
if ! test -f "$O_CHROOT" || ! test -x "$O_CHROOT"; then
    printf 'host chroot is not a regular executable\n' >&2
    exit 126
fi
for trusted in "$O_CHROOT" "${O_CHROOT%/*}" /usr /; do
    read -r owner mode <<< "$(/usr/bin/stat -Lc '%u %a' -- "$trusted")"
    if ! trusted_root_mode "$owner" "$mode"; then
        printf 'untrusted host chroot path ownership/mode: %s\n' "$trusted" >&2
        exit 126
    fi
done
export O_CHROOT
r=$(realpath -- "$(dirname -- "$0")")
test "$(pwd -P)" = "$r"
test -d /opt/pulsegate/ubuntu24
test -d "$r/tmp"
export O_STAGE="$r"
exec unshare --user --map-current-user --keep-caps --mount --pid --fork --kill-child=SIGKILL --net /bin/bash -c '
set -euo pipefail
umask 077
rootfs=/opt/pulsegate/ubuntu24
mount --make-rprivate /
mount --bind "$rootfs" "$rootfs"
mount -o remount,bind,ro "$rootfs"
mount --bind "$O_STAGE" "$rootfs/home/pulsegate"
mount --bind "$O_STAGE/tmp" "$rootfs/tmp"
mount -t proc proc "$rootfs/proc"
ip link set lo up
links=$(ip -j address show)
r4=$(ip -j -4 route show table main)
r6=$(ip -j -6 route show table main)
exec "$O_CHROOT" "$rootfs" /usr/bin/env -i -C /home/pulsegate HOME=/home/pulsegate/private-home PATH=/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin LANG=C.UTF-8 LC_ALL=C.UTF-8 GOTOOLCHAIN=local GOENV=off GO111MODULE=off GOPROXY=off GOSUMDB=off GOCACHE=/home/pulsegate/private-home/go-cache GOTMPDIR=/tmp TMPDIR=/tmp O_NET_LINKS="$links" O_NET_ROUTES4="$r4" O_NET_ROUTES6="$r6" /usr/bin/setpriv --no-new-privs --bounding-set=-all --inh-caps=-all --ambient-caps=-all -- "$@"
' rootless "$@"
