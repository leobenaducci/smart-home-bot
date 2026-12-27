#!/bin/sh
# The portal's account, then the server. The password is derived by the
# deployer, so a new one there is a new one here on the next start.
set -eu
[ -n "${GIT_ACCOUNT_PASSWORD:-}" ] || { echo "GIT_ACCOUNT_PASSWORD is empty" >&2; exit 1; }
forgejo migrate >/dev/null
# Its command line takes a password only as an argument, which is visible in
# this container's process list for that moment: one process, one user, here.
if forgejo admin user list --admin | awk 'NR > 1 { print $2 }' | grep -qx house; then
  forgejo admin user change-password --username house --password "$GIT_ACCOUNT_PASSWORD" --must-change-password=false >/dev/null
else
  forgejo admin user create --admin --username house --email house@localhost.invalid \
    --password "$GIT_ACCOUNT_PASSWORD" --must-change-password=false >/dev/null
fi
unset GIT_ACCOUNT_PASSWORD
exec forgejo web
