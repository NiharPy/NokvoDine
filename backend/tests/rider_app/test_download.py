"""Where a rider gets the app.

⚠️ THIS ENDPOINT EXISTS BECAUSE WHATSAPP CANNOT CARRY AN APK. The Cloud API's
document type list is closed — txt, doc/docx, xls/xlsx, ppt/pptx, pdf — and
`application/vnd.android.package-archive` is not on it, so the invite carries a
link and this is what the link opens.
"""

from __future__ import annotations

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.core.config import settings


@pytest_asyncio.fixture
async def client():
    from fastapi import FastAPI

    from app.api.rider_app import router

    app = FastAPI()
    app.include_router(router)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        yield c


async def test_it_redirects_to_the_published_apk(client, monkeypatch):
    monkeypatch.setattr(settings, "spaces_bucket", "nokvo-dine-media")
    monkeypatch.setattr(settings, "spaces_region", "sfo3")
    monkeypatch.setattr(settings, "spaces_cdn_host", "")

    response = await client.get("/api/rider/app", follow_redirects=False)

    assert response.status_code == 302
    assert response.headers["location"] == (
        "https://nokvo-dine-media.sfo3.digitaloceanspaces.com/rider/nokvo-rider.apk"
    )


async def test_the_redirect_is_temporary(client, monkeypatch):
    """⚠️ 302, NEVER 301. A permanent redirect is cached by the handset
    forever, and the entire point of this endpoint is that where the file lives
    can change without asking Meta to re-approve a template button."""
    monkeypatch.setattr(settings, "spaces_bucket", "nokvo-dine-media")
    monkeypatch.setattr(settings, "spaces_region", "sfo3")

    response = await client.get("/api/rider/app", follow_redirects=False)
    assert response.status_code == 302
    assert response.status_code != 301


async def test_unconfigured_storage_is_an_honest_404(client, monkeypatch):
    """A rider who taps a download button and lands on a 404 has learned
    something true; one who lands on a malformed URL has learned that the app
    is broken."""
    monkeypatch.setattr(settings, "spaces_bucket", "")

    response = await client.get("/api/rider/app", follow_redirects=False)

    assert response.status_code == 404
    assert "not published" in response.json()["detail"]


async def test_a_cdn_host_wins_when_one_is_set(client, monkeypatch):
    monkeypatch.setattr(settings, "spaces_bucket", "nokvo-dine-media")
    monkeypatch.setattr(settings, "spaces_region", "sfo3")
    monkeypatch.setattr(settings, "spaces_cdn_host", "cdn.example.test")

    response = await client.get("/api/rider/app", follow_redirects=False)

    assert response.headers["location"].startswith("https://cdn.example.test/")
