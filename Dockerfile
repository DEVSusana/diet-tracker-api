# Reusable multi-stage Dockerfile for FastAPI microservices
# Stages:
#   - builder: compiles/installs production dependencies
#   - test:    runs pytest suite against the codebase
#   - runtime: minimal non-root production image

ARG PYTHON_VERSION=3.12-slim

FROM python:${PYTHON_VERSION} AS builder
WORKDIR /build
COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

FROM python:${PYTHON_VERSION} AS test
WORKDIR /app
COPY --from=builder /install /usr/local
COPY requirements.txt requirements-dev.txt ./
RUN pip install --no-cache-dir -r requirements-dev.txt
COPY app ./app
COPY tests ./tests
RUN python -m pytest -v

FROM python:${PYTHON_VERSION} AS runtime
ARG APP_MODULE=app.main:app
ARG APP_PORT=8000

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    APP_MODULE=${APP_MODULE} \
    APP_PORT=${APP_PORT}

# Create dedicated non-root user (UID 10001) for Kubernetes securityContext
RUN groupadd --gid 10001 appgroup \
    && useradd --uid 10001 --gid appgroup --shell /sbin/nologin --create-home appuser

WORKDIR /app
COPY --from=builder /install /usr/local
COPY --chown=10001:10001 app ./app

USER 10001:10001
EXPOSE ${APP_PORT}

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request, os; port = os.environ.get('PORT') or os.environ.get('APP_PORT', '8000'); urllib.request.urlopen(f'http://127.0.0.1:{port}/health')" || exit 1

CMD ["sh", "-c", "uvicorn ${APP_MODULE} --host 0.0.0.0 --port ${PORT:-${APP_PORT}}"]
