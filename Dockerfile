FROM python:3.12-slim AS base

ARG APP_UID=1000
ARG APP_GID=1000

WORKDIR /code
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

# OCR for scanned PDFs and photos (German trade documents)
RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-deu \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid "${APP_GID}" appuser \
    && useradd --uid "${APP_UID}" --gid "${APP_GID}" --create-home \
       --shell /usr/sbin/nologin appuser

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=appuser:appuser . .
RUN mkdir -p /data/raw /code/evidence \
    && chown appuser:appuser /code \
    && chown -R appuser:appuser /data/raw /code/evidence

USER appuser

# Dev stage: adds pytest/httpx so `make test` (docker compose exec api pytest)
# works. docker-compose.override.yml targets `dev`, while docker-compose.yml
# explicitly pins `target: base` (or pass `--target base` to `docker build`)
# so production images ship no test tooling.
FROM base AS dev
USER root
COPY --chown=appuser:appuser requirements-dev.txt .
RUN pip install --no-cache-dir -r requirements-dev.txt
USER appuser
