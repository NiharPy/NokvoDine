"""`/health`, `/ready`, and the difference between them.

⚠️ `/health` USED TO BE THE ONLY CHECK AND IT LIED. It returned
`{"status": "ok"}` unconditionally — no database, no loops — so an uptime
monitor pointed at it reported green with Postgres unreachable and every
background loop dead. These tests pin the distinction that replaced it.
"""

from __future__ import annotations

import time

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.core import observability as obs

pytestmark = pytest.mark.asyncio


@pytest.fixture
def app():
    from app.main import app as application

    return application


@pytest.fixture
async def client(app: FastAPI):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        yield c


@pytest.fixture(autouse=True)
def clean_loops():
    obs.forget_loops()
    obs.reset_rate_limit()
    yield
    obs.forget_loops()


# ------------------------------------------------------------------ liveness


async def test_health_is_cheap_and_does_not_touch_the_database(client, monkeypatch):
    """⚠️ A LIVENESS PROBE THAT CAN BLOCK RESTARTS HEALTHY CONTAINERS. If this
    consulted Postgres, a slow database would look like a dead process and
    Docker would kill the very containers still serving traffic."""
    def explode(*_a, **_k):
        raise AssertionError("/health must not open a session")

    monkeypatch.setattr("app.main.SessionLocal", explode)

    response = await client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


# ----------------------------------------------------------------- readiness


async def test_ready_reports_a_dead_database(client, monkeypatch):
    class Broken:
        async def __aenter__(self):
            raise ConnectionRefusedError("no route to host")

        async def __aexit__(self, *_a):
            return False

    monkeypatch.setattr("app.main.SessionLocal", lambda: Broken())

    response = await client.get("/ready")

    assert response.status_code == 503
    assert response.json()["status"] == "degraded"
    # ⚠️ NAMES THE FAILING CHECK. "Not ready" is not actionable; "database:
    # unavailable" is the difference between a page and a fix.
    assert "unavailable" in response.json()["checks"]["database"]


async def test_ready_reports_a_stalled_loop(client, monkeypatch):
    """⚠️ THE FAILURE THE ARCHITECTURE ACTUALLY HAS. Nine loops run inside this
    process; one dying stops no request, closes no port and — before this —
    changed no signal. The notifier can die and orders keep being accepted while
    no diner is ever told anything again."""
    monkeypatch.setattr("app.main.SessionLocal", _working_session())
    obs.register_loop("notifier", 5.0)
    # Rewind its heartbeat well past three intervals.
    obs._BEATS["notifier"] = (time.time() - 300, 5.0)

    response = await client.get("/ready")

    assert response.status_code == 503
    assert "notifier" in response.json()["checks"]["loops"]["stale_seconds"]


async def test_a_loop_within_its_interval_is_not_stale(client, monkeypatch):
    """⚠️ THREE INTERVALS, NOT ONE. The backoff loops sleep up to 30 seconds
    when idle; a check that flapped on ordinary quiet would be muted within a
    week, and a muted alert catches nothing."""
    monkeypatch.setattr("app.main.SessionLocal", _working_session())
    obs.register_loop("relay", 30.0)
    obs._BEATS["relay"] = (time.time() - 45, 30.0)

    response = await client.get("/ready")

    assert response.status_code == 200


async def test_an_ephemeral_secret_key_is_a_readiness_failure(
    client, monkeypatch
):
    """⚠️ IT WAS A STARTUP WARNING AND THAT IS NO LONGER ENOUGH. The same key
    signs rider links, tracking links and order-history links — so an ephemeral
    one means every link this product hands out dies at the next restart and
    verifies on no other worker. That is a broken deployment."""
    monkeypatch.setattr("app.main.SessionLocal", _working_session())
    monkeypatch.setattr("app.core.config.settings.secret_key", "")

    response = await client.get("/ready")

    assert response.status_code == 503
    assert response.json()["checks"]["secret_key"] == "ephemeral"


async def test_ready_is_green_when_everything_is(client, monkeypatch):
    monkeypatch.setattr("app.main.SessionLocal", _working_session())
    monkeypatch.setattr("app.core.config.settings.secret_key", "a-real-key")
    obs.register_loop("relay", 30.0)

    response = await client.get("/ready")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def _working_session():
    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        async def execute(self, *_a, **_k):
            return None

    return lambda: Session()


# ------------------------------------------------------------------ metrics


async def test_metrics_exposes_the_loop_gauges(client):
    obs.register_loop("notifier", 5.0)

    body = (await client.get("/metrics")).text

    assert "nokvo_loop_heartbeat_seconds" in body
    # ⚠️ THE INTERVAL IS PUBLISHED TOO, so one alert rule covers all nine loops
    # by comparing against each loop's own expectation instead of nine
    # thresholds hardcoded in a config that drifts from the code.
    assert 'nokvo_loop_interval_seconds{loop="notifier"} 5.0' in body


async def test_a_registered_loop_that_never_ticks_still_has_a_series(client):
    """⚠️ AN ALERT CANNOT FIRE ON A METRIC THAT DOES NOT EXIST. Registering at
    start time means a loop that died on its first tick shows a stale timestamp
    rather than no series at all."""
    obs.register_loop("catalog_syncer", 60.0)

    assert 'loop="catalog_syncer"' in (await client.get("/metrics")).text
