#!/bin/bash
# Runs once, on the first start of an empty Postgres volume (official image behaviour).
# Creates the two login roles and the databases. Passwords come from the environment,
# which is why this is a .sh file and not a .sql file.
set -euo pipefail

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
     -v app_pw="$APP_DB_PASSWORD" -v reader_pw="$READER_PASSWORD" <<'SQL'
-- app_user: owns the `app` database (saved questions, runs, history, traces).
CREATE ROLE app_user LOGIN PASSWORD :'app_pw';
CREATE DATABASE app OWNER app_user;
-- By default every role may connect to every database. Close that for `app`,
-- so `reader` (the AI's tools) cannot even open a connection to the history.
REVOKE ALL ON DATABASE app FROM PUBLIC;

-- reader: the only role the MCP tools use. It starts with no privileges at all;
-- each dataset script grants it SELECT on that dataset and nothing else.
CREATE ROLE reader LOGIN PASSWORD :'reader_pw';
-- Extra layers, applied to every reader session:
ALTER ROLE reader SET default_transaction_read_only = on;  -- writes refused even if granted
ALTER ROLE reader SET statement_timeout = '5s';            -- runaway queries are cancelled

CREATE DATABASE ds_music;
REVOKE ALL ON DATABASE ds_music FROM PUBLIC;
SQL
