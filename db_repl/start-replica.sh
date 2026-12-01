#!/bin/bash
set -euo pipefail

if [ "$(id -u)" -eq 0 ]; then
  install -d -m 0700 -o postgres -g postgres /var/lib/postgresql/data
  exec gosu postgres "$0" "$@"
fi

umask 077
passfile=$(mktemp /tmp/pr7-pgpass.XXXXXX)
printf 'db:5432:replication:repl_user:%s\n' "$(printf '%s' "$REPL_PASSWORD" | sed 's/[\\:]/\\&/g')" > "$passfile"
conninfo="host=db port=5432 user=repl_user passfile=$passfile application_name=db-replica"

if [ ! -s "$PGDATA/PG_VERSION" ]; then
  test ! -e "$PGDATA"
  staging=$(mktemp -d /var/lib/postgresql/data/.basebackup.XXXXXX)
  trap 'rm -rf -- "$staging"' EXIT
  pg_basebackup --dbname="$conninfo" --pgdata="$staging" --wal-method=stream --write-recovery-conf --no-password
  mv -T -- "$staging" "$PGDATA"
  trap - EXIT
fi

exec postgres -D "$PGDATA" -c "primary_conninfo=$conninfo"
