# Two-stage build, as in nc-inflator: dependencies go into a venv in the builder,
# the runtime gets that venv plus the code and runs as a non-root user.
FROM python:3.12-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build
COPY pyproject.toml ./
COPY tools/pyproject_deps.py tools/
RUN python tools/pyproject_deps.py > requirements.txt \
    && python -m venv /venv \
    && /venv/bin/pip install --upgrade pip \
    && /venv/bin/pip install -r requirements.txt


FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/venv/bin:$PATH" \
    FLASK_APP=app \
    HOME=/home/console

# curl: the container health check.
RUN apt-get update && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 console

COPY --from=builder /venv /venv

WORKDIR /var/appbuilder
COPY . .

USER console

EXPOSE 5000

CMD ["gunicorn", "-c", "gunicorn.conf.py", "wsgi:app"]


# Tests and lint: the runtime plus the dev extras.
FROM runtime AS dev
USER root
RUN python tools/pyproject_deps.py dev > /tmp/requirements-dev.txt \
    && pip install --no-cache-dir -r /tmp/requirements-dev.txt \
    && rm /tmp/requirements-dev.txt
USER console
