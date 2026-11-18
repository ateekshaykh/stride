# Playwright's image ships Chromium and its system libraries; keep its version in step with
# the playwright pin in requirements.txt.
FROM mcr.microsoft.com/playwright/python:v1.65.2-noble

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# The SQLite database lives in /data so it survives container restarts (mount a volume there).
# REQUIRE_LOGIN keeps the app closed until you create an account:
#   docker exec -it <container> python manage.py create-user you@example.com
# BACKUP_DIR makes the app back the database up daily into the same volume (7 kept). That guards against a
# bad deploy or a damaged file, not against losing the disk: copy backups somewhere else too.
# Memory: measured in this image, four Chromiums at once (two Compares running together) peaked around 0.8 GiB, so the
# app's default COMPARE_PARALLELISM=2 is fine from about 1 GiB up. Set -e COMPARE_PARALLELISM=1 for a smaller
# container, at the cost of a Compare taking about twice as long.
ENV REQUIRE_LOGIN=1 \
    DATABASE_URL=sqlite:////data/analysis_results.db \
    BACKUP_DIR=/data/backups \
    PORT=8000 \
    LOG_FORMAT=json
RUN mkdir /data && chown pwuser:pwuser /data
VOLUME /data
USER pwuser

EXPOSE 8000
# Healthy only while the app can reach its database (the /healthz route).
HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=3 \
  CMD ["sh", "-c", "python -c \"import urllib.request; urllib.request.urlopen('http://127.0.0.1:${PORT}/healthz', timeout=4)\""]
# One process is plenty; for more see "Running more than one process" in the README. Set ALLOWED_HOSTS to
# the name this is served under.
# `exec` makes the server itself the container's main process, so `docker stop` reaches it (SIGTERM is how running
# jobs get marked as interrupted); without it the shell would keep the signal.
CMD ["sh", "-c", "exec waitress-serve --listen=0.0.0.0:${PORT} --threads=8 wsgi:app"]
