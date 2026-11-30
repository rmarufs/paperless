FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends antiword \
    && rm -rf /var/lib/apt/lists/*

RUN groupadd --system app \
    && useradd --system --gid app --no-create-home --shell /usr/sbin/nologin appuser

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=appuser:app alembic.ini ./
COPY --chown=appuser:app app ./app
COPY --chown=appuser:app migrations ./migrations
COPY --chown=appuser:app scripts/start.sh ./scripts/start.sh
RUN chmod +x ./scripts/start.sh

USER appuser

EXPOSE 8000

CMD ["./scripts/start.sh"]
