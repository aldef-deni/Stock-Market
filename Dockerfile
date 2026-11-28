# Aldef Market Reader — image untuk dashboard (web) dan scheduler.
# Rahasia TIDAK dimasukkan ke image: berikan lewat .env (docker compose env_file).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    ALDEF_HOME=/app \
    TZ=UTC

WORKDIR /app
RUN useradd --create-home --uid 1000 aldef

COPY pyproject.toml README.md ./
COPY aldef ./aldef
RUN pip install .

COPY config ./config
COPY data ./data
RUN mkdir -p logs reports data/ohlcv && chown -R aldef:aldef /app

USER aldef
EXPOSE 8000
HEALTHCHECK --interval=60s --timeout=5s --start-period=20s \
  CMD python -c "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4).status == 200 else 1)"

CMD ["aldef", "web", "--host", "0.0.0.0", "--port", "8000"]
