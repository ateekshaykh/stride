#!/usr/bin/env bash
# Builds the image and checks the things only a real container can show: it starts, stays closed
# until an account exists, can launch its bundled Chromium as the non-root user, can write the
# /data volume, and keeps accounts and sessions across a restart.
#   scripts/docker-smoke.sh            (needs a running Docker daemon)
set -euo pipefail

IMAGE=${IMAGE:-website-analyzer-smoke}
NAME=analyzer-smoke
PORT=${PORT:-18000}
JAR=$(mktemp)
EMAIL=smoke@example.com
PASSWORD='a smoke-test password'

cleanup() {
  docker logs "$NAME" 2>&1 | tail -n 30 || true
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  docker volume rm -f "${NAME}-data" >/dev/null 2>&1 || true
  rm -f "$JAR"
}
trap cleanup EXIT

fail() { echo "FAIL: $*" >&2; exit 1; }
status() { curl -s -o /dev/null -w '%{http_code}' "$@"; }

wait_until_up() {
  for _ in $(seq 1 60); do
    [ "$(status "http://127.0.0.1:$PORT/login" || true)" = 200 ] && return 0
    sleep 1
  done
  fail "the app did not start answering on port $PORT"
}

start() {
  docker run -d --name "$NAME" -p "$PORT:8000" -v "${NAME}-data:/data" "$IMAGE" >/dev/null
  wait_until_up
}

docker build -t "$IMAGE" .
start

echo "-- the health check answers, and Docker marks the container healthy"
[ "$(status "http://127.0.0.1:$PORT/healthz")" = 200 ] || fail "/healthz did not answer 200"
for _ in $(seq 1 40); do
  [ "$(docker inspect --format '{{.State.Health.Status}}' "$NAME")" = healthy ] && break
  sleep 3
done
[ "$(docker inspect --format '{{.State.Health.Status}}' "$NAME")" = healthy ] || fail "the container never became healthy"

echo "-- closed until an account exists"
[ "$(status "http://127.0.0.1:$PORT/tracked")" = 401 ] || fail "/tracked should need a login"
[ "$(status "http://127.0.0.1:$PORT/")" = 302 ] || fail "/ should redirect to the login page"

echo "-- bundled Chromium launches as the container user"
docker exec "$NAME" python -c "
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    b = p.chromium.launch()
    page = b.new_page()
    page.goto('data:text/html,<h1>ok</h1>')
    assert page.inner_text('h1') == 'ok'
    b.close()
print('chromium ok')"

echo "-- create an account, sign in, use the app"
printf '%s\n' "$PASSWORD" | docker exec -i "$NAME" python manage.py create-user "$EMAIL" --password-stdin
[ "$(status -c "$JAR" -d "email=$EMAIL" --data-urlencode "password=$PASSWORD" "http://127.0.0.1:$PORT/login")" = 302 ] || fail "login failed"
[ "$(status -b "$JAR" "http://127.0.0.1:$PORT/tracked")" = 200 ] || fail "signed-in request failed"
[ "$(status -b "$JAR" -H 'Content-Type: application/json' -d '{"url":"https://example.com","frequency":"daily"}' "http://127.0.0.1:$PORT/tracked")" = 201 ] || fail "writing to the database failed"

echo "-- a restart keeps the data, the account and the session"
docker restart "$NAME" >/dev/null
wait_until_up
[ "$(status -b "$JAR" "http://127.0.0.1:$PORT/tracked")" = 200 ] || fail "the session did not survive a restart"
curl -s -b "$JAR" "http://127.0.0.1:$PORT/tracked" | grep -q '"url":"https://example.com"' || fail "tracked URL was lost"

echo "-- a foreign Host header is refused"
[ "$(status -H 'Host: evil.example' "http://127.0.0.1:$PORT/login")" = 400 ] || fail "Host check is not active"

echo "docker smoke test passed"
