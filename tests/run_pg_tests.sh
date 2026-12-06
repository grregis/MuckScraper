#!/usr/bin/env bash
# Run the tests that need real Postgres against a throwaway database.
#
# The suite normally runs on in-memory SQLite (no test may touch DATABASE_URL,
# since self-hosters run it in their own containers). A few tests check
# Postgres-only behaviour (pgvector, bool_or, the search columns) and skip
# unless API_TEST_DATABASE_URL is set. This script starts a disposable
# pgvector container on its own network, adds what the migrations would
# (vector, pg_trgm, unaccent, immutable_unaccent), runs those tests, and
# removes everything. Your own database is never involved.
#
# Usage (from the repo root, Docker required):
#   tests/run_pg_tests.sh                         # every test that uses API_TEST_DATABASE_URL
#   tests/run_pg_tests.sh tests/test_recent_pool_db.py   # just these
# Environment:
#   IMAGE     image to run pytest in (default: muckscraper-scheduler)
#   PG_IMAGE  Postgres image (default: pgvector/pgvector:pg14, as in docker-compose.yml)
set -euo pipefail

IMAGE="${IMAGE:-muckscraper-scheduler}"
PG_IMAGE="${PG_IMAGE:-pgvector/pgvector:pg14}"
NAME="muckscraper-pgtest-$$"
NET="$NAME-net"
REPO="$(cd "$(dirname "$0")/.." && pwd)"

cleanup() {
    docker rm -f "$NAME" >/dev/null 2>&1 || true
    docker network rm "$NET" >/dev/null 2>&1 || true
}
trap cleanup EXIT

if [ "$#" -eq 0 ]; then
    mapfile -t TESTS < <(cd "$REPO" && grep -l "API_TEST_DATABASE_URL" tests/test_*.py)
else
    TESTS=("$@")
fi
if [ "${#TESTS[@]}" -eq 0 ]; then
    echo "No tests use API_TEST_DATABASE_URL." >&2
    exit 0
fi

docker network create "$NET" >/dev/null
docker run -d --name "$NAME" --network "$NET" \
    -e POSTGRES_PASSWORD=test -e POSTGRES_DB=apitest "$PG_IMAGE" >/dev/null

# The image's init script restarts the server once, so wait for the database
# itself to answer a query, not only for the port.
for _ in $(seq 1 60); do
    if docker exec "$NAME" psql -U postgres -d apitest -qtAc "select 1" >/dev/null 2>&1; then
        break
    fi
    sleep 1
done

docker exec -i "$NAME" psql -U postgres -d apitest -v ON_ERROR_STOP=1 -q <<'SQL'
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS unaccent;
CREATE OR REPLACE FUNCTION immutable_unaccent(text) RETURNS text
    LANGUAGE sql IMMUTABLE PARALLEL SAFE STRICT
    AS $$ SELECT public.unaccent('public.unaccent', $1) $$;
SQL

docker run --rm --network "$NET" -v "$REPO":/w -w /w \
    -e DATABASE_URL=sqlite:// -e SECRET_KEY=pg-test \
    -e API_TEST_DATABASE_URL="postgresql://postgres:test@$NAME:5432/apitest" \
    -e PYTHONPATH=/w -e PYTHONDONTWRITEBYTECODE=1 \
    --entrypoint python "$IMAGE" -m pytest -q -p no:warnings -p no:cacheprovider -rs "${TESTS[@]}"
