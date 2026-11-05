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

echo "-- the security headers are on real responses"
headers=$(curl -s -D - -o /dev/null "http://127.0.0.1:$PORT/login")
for h in "Content-Security-Policy:" "X-Frame-Options: DENY" "X-Content-Type-Options: nosniff"; do
  grep -qi "^$h" <<<"$headers" || fail "missing header: $h"
done
grep -qi "script-src 'self'" <<<"$headers" || fail "the Content-Security-Policy does not restrict scripts"

echo "-- closed until an account exists"
[ "$(status "http://127.0.0.1:$PORT/tracked")" = 401 ] || fail "/tracked should need a login"
[ "$(status "http://127.0.0.1:$PORT/")" = 200 ] || fail "/ should show the landing page"
# The page is read into a variable first. `curl | grep -q` is not safe under pipefail: grep -q exits at its first
# match, curl then fails to write the rest of the page (exit 23), and the pipeline reports a failure even though
# the text was found. Whether that happens depends on timing, so it passed or failed at random.
landing=$(curl -s "http://127.0.0.1:$PORT/")
grep -q 'id="myForm"' <<<"$landing" && fail "/ must not show the analyzer to someone who is not signed in"
grep -q 'href="/login"' <<<"$landing" || fail "the landing page should link to the login page"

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
tracked=$(curl -s -b "$JAR" "http://127.0.0.1:$PORT/tracked")
grep -q '"url":"https://example.com"' <<<"$tracked" || fail "tracked URL was lost"

echo "-- the daily backup ran at startup, and a manual one works"
for _ in $(seq 1 30); do
  [ "$(docker exec "$NAME" sh -c 'ls /data/backups 2>/dev/null | wc -l')" -ge 1 ] && break
  sleep 2
done
[ "$(docker exec "$NAME" sh -c 'ls /data/backups | wc -l')" -ge 1 ] || fail "no automatic backup appeared in /data/backups"
backup_output=$(MSYS_NO_PATHCONV=1 docker exec "$NAME" python manage.py backup --to /data/manual) || fail "manage.py backup failed"
grep -q "Backed up to /data/manual/analysis-" <<<"$backup_output" || fail "manage.py backup did not report a backup"
docker exec -i "$NAME" python - <<'PY' || fail "the backup is not a readable copy of the data"
import glob, sqlite3
path = sorted(glob.glob('/data/manual/analysis-*.db'))[-1]
db = sqlite3.connect(path)
assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
assert db.execute("SELECT count(*) FROM user WHERE email = 'smoke@example.com'").fetchone()[0] == 1
assert db.execute("SELECT count(*) FROM tracked_url").fetchone()[0] == 1
PY

echo "-- a job left running by a dead process is failed when the server starts again"
docker exec -i "$NAME" python - <<'PY'
import app  # loads every module, so the tables exist
from datetime import timedelta
from core import app as flask_app, db
from models import Job, _utcnow
with flask_app.app_context():
    old = _utcnow() - timedelta(hours=2)
    job = Job(job_type='analyze', status='running', public_id='stale-smoke-job', url='https://example.com',
                  stage='Fetching the page', created_at=old, updated_at=old)
    db.session.add(job)
    db.session.commit()
PY
docker restart "$NAME" >/dev/null
wait_until_up
stale=$(docker exec "$NAME" python -c "
import app
from core import app as flask_app
from models import Job
with flask_app.app_context():
    print(Job.query.filter_by(public_id='stale-smoke-job').one().status)")
[ "$stale" = error ] || fail "the stale job is still '$stale' after a restart"

echo "-- stopping the server while an analysis runs marks it interrupted straight away"
job=$(curl -s -b "$JAR" -H 'Content-Type: application/json' -d '{"param_name":"https://example.com","refresh":true}' "http://127.0.0.1:$PORT/analyze" | sed -n 's/.*"jobId":\([0-9]*\).*/\1/p')
[ -n "$job" ] || fail "could not start an analysis"
docker stop -t 20 "$NAME" >/dev/null
docker start "$NAME" >/dev/null
wait_until_up
state=$(curl -s -b "$JAR" "http://127.0.0.1:$PORT/jobs/$job")
case "$state" in
  *'"status":"error"'*interrupted*|*interrupted*'"status":"error"'*) echo "   the running job was marked interrupted by the shutdown" ;;
  *'"status":"done"'*) echo "   (the analysis finished before the stop, so the shutdown path was not exercised this time)" ;;
  *'"status":"error"'*) echo "   (the analysis failed for another reason before the stop: $state)" ;;
  *) fail "after stop and start the job is not finished: $state" ;;
esac

echo "-- a foreign Host header is refused"
[ "$(status -H 'Host: evil.example' "http://127.0.0.1:$PORT/login")" = 400 ] || fail "Host check is not active"

echo "docker smoke test passed"
