FROM node:22.20.0-slim AS frontend-builder

WORKDIR /srv/frontend
RUN npm install --global npm@11.6.2
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.11-slim AS builder

RUN apt-get update \
    && apt-get install -y --no-install-recommends git build-essential pkg-config libffi-dev libpq-dev \
    && rm -rf /var/lib/apt/lists/* \
    && python -m venv /opt/venv
ENV PATH="/opt/venv/bin:${PATH}"
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

FROM python:3.11-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates libpq5 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --uid 10001 --create-home app
ENV PATH="/opt/venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1
WORKDIR /srv/oap
COPY --from=builder /opt/venv /opt/venv
COPY instance.py alembic.ini ./
COPY instance/ ./instance/
COPY alembic/ ./alembic/
COPY --from=frontend-builder /srv/frontend/dist/frontend/browser/ ./frontend/dist/frontend/browser/
COPY --from=frontend-builder /srv/frontend/dist/authentication/browser/ ./frontend/dist/authentication/browser/
RUN mkdir -p logs && chown app logs
USER 10001
EXPOSE 3000
CMD ["python", "instance.py"]
