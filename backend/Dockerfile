# The API and its nine background loops.
#
# ⚠️ MULTI-STAGE, SO THE BUILD TOOLCHAIN NEVER SHIPS. `asyncpg`, `argon2-cffi`
# and `cryptography` all compile, which needs gcc and headers — none of which
# should exist in a container reachable from the internet.

FROM python:3.13-slim AS build

ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN apt-get update \
 && apt-get install -y --no-install-recommends build-essential libpq-dev \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /build
COPY backend/requirements.txt .
RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --upgrade pip \
 && /opt/venv/bin/pip install -r requirements.txt


FROM python:3.13-slim AS runtime

# ⚠️ NOT ROOT. A container that is reachable from the internet and runs as root
# turns any RCE into a host compromise. The app writes nothing to disk — images
# go to Spaces and everything else to Postgres — so it needs no writable path.
RUN useradd --create-home --uid 10001 nokvo

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
# PYTHONUNBUFFERED is load-bearing here, not hygiene: stdout is the log
# transport (json-file -> promtail -> loki), and a buffered stream means the
# lines describing a crash are still in the buffer when the process dies.

RUN apt-get update \
 && apt-get install -y --no-install-recommends libpq5 curl \
 && rm -rf /var/lib/apt/lists/*

COPY --from=build /opt/venv /opt/venv
WORKDIR /app
COPY --chown=nokvo:nokvo backend/ /app/

USER nokvo
EXPOSE 8000

# ⚠️ LIVENESS USES `/health`, NEVER `/ready`. `/ready` goes red when Postgres is
# unreachable — and restarting the API does not fix a database. A container
# that restart-loops during a database incident turns one outage into two.
HEALTHCHECK --interval=30s --timeout=3s --start-period=20s --retries=3 \
  CMD curl -fsS http://localhost:8000/health || exit 1

# Two workers. See README §66 — every background loop is now guarded by an
# advisory lock or SKIP LOCKED, which is what makes more than one safe.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--workers", "2", "--no-access-log"]
