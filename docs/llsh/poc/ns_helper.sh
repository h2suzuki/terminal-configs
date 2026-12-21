#!/bin/sh
# PoC root helper: run CMD as USER with the existing protected paths of the current repo read-only.
# Usage (as root, from the repo top): ns_helper.sh USER CMD...   Not for sudoers as is: no argument checks.
set -eu
user=$1; shift
exec unshare --mount --propagation private -- sh -c '
for p in .git .claude .mcp.json; do
  [ -e "$p" ] && mount --bind "$p" "$p" && mount -o remount,bind,ro "$p"
done
for s in /run/docker.sock "/run/user/$(id -u "$0")/bus"; do
  [ -S "$s" ] && mount --bind /dev/null "$s"
done
exec setpriv --reuid="$0" --regid="$0" --init-groups --no-new-privs -- "$@"
' "$user" "$@"
