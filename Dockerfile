FROM python:3.13-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --uid 10001 --create-home --shell /usr/sbin/nologin monitor \
    && install -d -o monitor -g monitor -m 0700 /data \
    && install -d -o monitor -g monitor -m 0750 /geoip

COPY --chown=monitor:monitor app app
COPY --chown=monitor:monitor wsgi.py .

USER 10001:10001
EXPOSE 8080
VOLUME ["/data", "/geoip"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=3).read()"]

CMD ["gunicorn", "--no-control-socket", "--bind=0.0.0.0:8080", "--workers=1", "--threads=4", "--timeout=45", "--access-logfile=-", "--error-logfile=-", "wsgi:app"]
