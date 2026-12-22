#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Check the hand-over to Auto-Ontology against a throwaway Postgres.
# Does not touch your running stack, its data or your .env.
set -euo pipefail
cd "$(dirname "$0")/.."
NAME=kpi-trust-check PORT=5447
trap 'docker rm -fv $NAME >/dev/null 2>&1 || true' EXIT
docker rm -fv "$NAME" >/dev/null 2>&1 || true
docker run -d --name "$NAME" -e POSTGRES_PASSWORD=demo-only \
  -p "127.0.0.1:$PORT:5432" pgvector/pgvector:pg17 >/dev/null
ok=0
for _ in $(seq 60); do
  if docker exec "$NAME" psql -U postgres -c 'select 1' >/dev/null 2>&1; then
    ok=$((ok + 1)); [[ $ok -ge 3 ]] && break
  else ok=0; fi
  sleep 1
done
[[ $ok -ge 3 ]] || { echo "Postgres did not start" >&2; exit 1; }

TMP=$(mktemp -d)
uv run kpi-trust --out "$TMP" run >/dev/null
uv run kpi-trust --out "$TMP" export >/dev/null
docker exec "$NAME" psql -q -U postgres -c 'CREATE DATABASE techops' -c 'CREATE DATABASE store'
docker exec -i "$NAME" psql -q -U postgres -d techops -v ON_ERROR_STOP=1 \
  <"$TMP/postgres/techops.sql"

cd ../..
export POSTGRES_USER=postgres POSTGRES_PASSWORD=demo-only POSTGRES_HOST=localhost
export POSTGRES_PORT=$PORT POSTGRES_DATABASE=store
uv run alembic upgrade head >/dev/null 2>&1
uv run python demo/pharma-kpi/integration/check_auto_ontology.py "$TMP" \
  "postgresql://kpi_reader:demo-only@localhost:$PORT/techops"
