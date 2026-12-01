#!/bin/bash
set -euo pipefail

psql -X -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
\getenv app_password DB_PASSWORD
\getenv repl_password REPL_PASSWORD
CREATE ROLE botmon LOGIN PASSWORD :'app_password';
CREATE ROLE repl_user LOGIN REPLICATION PASSWORD :'repl_password';
GRANT USAGE ON SCHEMA public TO botmon;
GRANT SELECT, INSERT ON public.emails, public.phone_numbers TO botmon;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO botmon;
SQL

printf '%s\n' 'host replication repl_user samenet scram-sha-256' >> "$PGDATA/pg_hba.conf"
