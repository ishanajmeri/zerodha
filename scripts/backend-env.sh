#!/usr/bin/env bash
# Runs a command on the host with the backend's environment: repo root as cwd (so .env is found), `backend` on
# PYTHONPATH, and DATABASE_URL pointed at the Docker Postgres. .env uses the compose hostname `db:5432`; on the
# host that is 127.0.0.1:$POSTGRES_HOST_PORT (a POSTGRES_HOST_PORT set in the shell wins over .env).
set -euo pipefail
cd "$(dirname "$0")/.."

port=${POSTGRES_HOST_PORT:-$(grep -E '^POSTGRES_HOST_PORT=' .env | cut -d= -f2- || true)}
port=${port:-5433}
url=$(grep -E '^DATABASE_URL=' .env | cut -d= -f2- || true)
if [ -n "$url" ]; then
  export DATABASE_URL=${url/@db:5432/@127.0.0.1:$port}
fi
export PYTHONPATH=backend${PYTHONPATH:+:$PYTHONPATH}

exec "$@"
