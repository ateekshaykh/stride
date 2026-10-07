# Playwright's image ships Chromium and its system libraries; keep its version in step with
# the playwright pin in requirements.txt.
FROM mcr.microsoft.com/playwright/python:v1.63.0-noble

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# The SQLite database lives in /data so it survives container restarts (mount a volume there).
# REQUIRE_LOGIN keeps the app closed until you create an account:
#   docker exec -it <container> python manage.py create-user you@example.com
ENV REQUIRE_LOGIN=1 \
    DATABASE_URL=sqlite:////data/analysis_results.db \
    PORT=8000
RUN mkdir /data && chown pwuser:pwuser /data
VOLUME /data
USER pwuser

EXPOSE 8000
# One process only (see wsgi.py); set ALLOWED_HOSTS to the name this is served under.
CMD ["sh", "-c", "waitress-serve --listen=0.0.0.0:${PORT} --threads=8 wsgi:app"]
