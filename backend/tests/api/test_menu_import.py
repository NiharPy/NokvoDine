"""Importing a menu from a PDF, over HTTP, on both routers.

WHAT THESE TESTS DEFEND. Everything before `publish` is a proposal: no diner,
no catalog and no order can see a `menu_import_items` row. `publish` is the one
crossing, and README §5 says pricing is deterministic code and nowhere else —
so the cases that matter most are the ones where publishing must REFUSE. A
dish nobody looked at, and a price a machine could not read, must never become
something a diner can order.

The extractor is stubbed. What is under test is the state machine, the refusals
and the tenancy — not whether a language model can read a menu, which no
assertion here could honestly make.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.menu.extract import ProposedDish
from app.models import MenuCategory, MenuItem, UserRole
from app.models.menu_import import ImportStatus, MenuImport
from tests.menu.conftest import make_pdf

pytestmark = pytest.mark.asyncio

PDF = make_pdf([["STARTERS", "Paneer Tikka 220"], ["Mutton Biryani 320"]])


@pytest.fixture
def dishes():
    """What the stubbed extractor proposes. Two priced, one not."""
    return [
        ProposedDish("Paneer Tikka", "Starters", 22000, "Char-grilled", True, 1, "…"),
        ProposedDish("Mutton Biryani", "Biryani", 32000, None, False, 2, "…"),
        ProposedDish("Thali", "Biryani", None, "Ask for today's", True, 2, "…"),
    ]


@pytest.fixture(autouse=True)
def _background_session(monkeypatch, sessions):
    """Point the extraction task at the test database.

    `_extract_later` deliberately opens a session of its own from
    `SessionLocal`: the request's session is closed the moment the response is
    sent, and a background task holding it would be using a connection that has
    gone home. Correct in production, and it means the task ignores
    `dependency_overrides` — so without this the suite would talk to the real
    database. Patched at the module global the task actually reads.
    """
    monkeypatch.setattr("app.menu.routes.SessionLocal", sessions)


@pytest.fixture(autouse=True)
def _stub_extractor(monkeypatch, dishes):
    """No model, no network.

    Patched at `MenuExtractor.pages`, which is the seam the importer calls —
    stubbing the importer instead would leave the wiring between them untested.
    """
    async def pages(self, texts):
        return dishes

    monkeypatch.setattr("app.menu.extract.MenuExtractor.pages", pages)


@pytest.fixture
async def merchant(client, make_user, sign_in, restaurant):
    sign_in(client, await make_user("owner", role=UserRole.owner,
                                    restaurant=restaurant))
    return client


def _upload():
    return {"file": ("menu.pdf", PDF, "application/pdf")}


async def _imported(client) -> dict:
    """Upload and wait for the background extraction to land."""
    created = await client.post("/api/menu/imports", files=_upload())
    assert created.status_code == 201, created.text
    return (await client.get(f"/api/menu/imports/{created.json()['id']}")).json()


# ------------------------------------------------------------------- reading


async def test_a_pdf_becomes_proposals(merchant):
    body = await _imported(merchant)

    assert body["status"] == ImportStatus.ready.value
    assert [i["name"] for i in body["items"]] == [
        "Paneer Tikka", "Mutton Biryani", "Thali",
    ]


async def test_an_unreadable_price_arrives_as_null_not_zero(merchant):
    """Zero is a real price a diner could order at. Null is a question."""
    body = await _imported(merchant)

    thali = next(i for i in body["items"] if i["name"] == "Thali")
    assert thali["price_paise"] is None


async def test_nothing_reaches_the_menu_before_publishing(merchant, db):
    await _imported(merchant)

    assert (await db.execute(select(MenuItem))).scalars().all() == []
    assert (await db.execute(select(MenuCategory))).scalars().all() == []


async def test_a_scanned_menu_fails_with_advice(merchant):
    """A PDF with no text layer is a failed row, not an empty success."""
    created = await merchant.post(
        "/api/menu/imports",
        files={"file": ("scan.pdf", make_pdf([[]]), "application/pdf")},
    )
    body = (await merchant.get(f"/api/menu/imports/{created.json()['id']}")).json()

    assert body["status"] == ImportStatus.failed.value
    assert "scan" in body["last_error"].lower()


async def test_a_file_that_is_not_a_pdf_is_refused_at_the_door(merchant):
    response = await merchant.post(
        "/api/menu/imports",
        files={"file": ("menu.pdf", b"\x89PNG\r\n\x1a\n rest", "application/pdf")},
    )

    assert response.status_code == 415


# ------------------------------------------------------------------ the rule


async def test_publishing_refuses_when_nothing_was_accepted(merchant):
    """A dish nobody looked at must not become a dish a diner can order."""
    body = await _imported(merchant)

    response = await merchant.post(f"/api/menu/imports/{body['id']}/publish")

    assert response.status_code == 409
    assert "accepted" in response.json()["detail"].lower()


async def test_publishing_refuses_an_accepted_dish_with_no_price(merchant):
    """THE MONEY RULE. The extractor leaves a price null precisely when it
    could not read one; publishing it would invent the number this whole
    module exists to protect."""
    body = await _imported(merchant)
    await merchant.post(
        f"/api/menu/imports/{body['id']}/decide-all", json={"decision": "accepted"}
    )

    response = await merchant.post(f"/api/menu/imports/{body['id']}/publish")

    assert response.status_code == 409
    # Named, so the reviewer knows which row to go and fix.
    assert "Thali" in response.json()["detail"]


async def test_a_reviewer_supplying_the_price_unblocks_it(merchant, db):
    body = await _imported(merchant)
    thali = next(i for i in body["items"] if i["name"] == "Thali")

    await merchant.patch(
        f"/api/menu/imports/{body['id']}/items/{thali['id']}",
        json={"price_paise": 25000, "decision": "accepted"},
    )
    await merchant.post(
        f"/api/menu/imports/{body['id']}/decide-all",
        json={"decision": "accepted", "only_priced": True},
    )
    response = await merchant.post(f"/api/menu/imports/{body['id']}/publish")

    assert response.status_code == 200
    names = {i.name: i.price_paise for i in
             (await db.execute(select(MenuItem))).scalars().all()}
    assert names == {
        "Paneer Tikka": 22000, "Mutton Biryani": 32000, "Thali": 25000,
    }


async def test_a_rejected_dish_creates_nothing(merchant, db):
    body = await _imported(merchant)
    biryani = next(i for i in body["items"] if i["name"] == "Mutton Biryani")

    await merchant.post(
        f"/api/menu/imports/{body['id']}/decide-all",
        json={"decision": "accepted", "only_priced": True},
    )
    await merchant.patch(
        f"/api/menu/imports/{body['id']}/items/{biryani['id']}",
        json={"decision": "rejected"},
    )
    await merchant.post(f"/api/menu/imports/{body['id']}/publish")

    names = [i.name for i in (await db.execute(select(MenuItem))).scalars().all()]
    assert "Mutton Biryani" not in names


async def test_publishing_twice_is_refused(merchant):
    body = await _imported(merchant)
    await merchant.post(
        f"/api/menu/imports/{body['id']}/decide-all",
        json={"decision": "accepted", "only_priced": True},
    )
    await merchant.post(f"/api/menu/imports/{body['id']}/publish")

    again = await merchant.post(f"/api/menu/imports/{body['id']}/publish")

    assert again.status_code == 409


# ----------------------------------------------------------------- publishing


async def test_categories_come_from_the_menu_itself(merchant, db):
    body = await _imported(merchant)
    await merchant.post(
        f"/api/menu/imports/{body['id']}/decide-all",
        json={"decision": "accepted", "only_priced": True},
    )
    await merchant.post(f"/api/menu/imports/{body['id']}/publish")

    titles = {c.title for c in
              (await db.execute(select(MenuCategory))).scalars().all()}
    assert titles == {"Starters", "Biryani"}


async def test_an_existing_category_is_reused_not_duplicated(
    merchant, db, restaurant
):
    """A second import must add to "Starters", not create "starters" beside it."""
    db.add(MenuCategory(restaurant_id=restaurant.id, slug="starters",
                        title="starters", sort_order=0))
    await db.commit()

    body = await _imported(merchant)
    await merchant.post(
        f"/api/menu/imports/{body['id']}/decide-all",
        json={"decision": "accepted", "only_priced": True},
    )
    await merchant.post(f"/api/menu/imports/{body['id']}/publish")

    titles = [c.title for c in
              (await db.execute(select(MenuCategory))).scalars().all()]
    assert sorted(titles) == ["Biryani", "starters"]


async def test_published_imports_cannot_be_deleted(merchant):
    """The row is the record of where those dishes came from."""
    body = await _imported(merchant)
    await merchant.post(
        f"/api/menu/imports/{body['id']}/decide-all",
        json={"decision": "accepted", "only_priced": True},
    )
    await merchant.post(f"/api/menu/imports/{body['id']}/publish")

    response = await merchant.delete(f"/api/menu/imports/{body['id']}")

    assert response.status_code == 409


# -------------------------------------------------------------------- tenancy


async def test_a_merchant_cannot_read_another_restaurants_import(
    client, db, make_user, sign_in, restaurant
):
    """404, not 403 — a distinct 403 confirms the id exists somewhere."""
    from app.models import Restaurant

    other = Restaurant(slug="other", name="Other Kitchen")
    db.add(other)
    await db.commit()
    await db.refresh(other)
    theirs = MenuImport(restaurant_id=other.id, filename="m.pdf",
                        status=ImportStatus.ready)
    db.add(theirs)
    await db.commit()
    await db.refresh(theirs)

    sign_in(client, await make_user("nosy", role=UserRole.owner,
                                    restaurant=restaurant))

    assert (await client.get(f"/api/menu/imports/{theirs.id}")).status_code == 404


async def test_a_superadmin_reaches_it_by_path(
    client, db, make_user, sign_in, restaurant
):
    sign_in(client, await make_user("rep", role=UserRole.superadmin))

    created = await client.post(
        f"/api/admin/restaurants/{restaurant.id}/menu-imports", files=_upload()
    )

    assert created.status_code == 201
    body = (await client.get(
        f"/api/admin/restaurants/{restaurant.id}/menu-imports/{created.json()['id']}"
    )).json()
    assert body["status"] == ImportStatus.ready.value
    assert len(body["items"]) == 3


async def test_an_owner_cannot_use_the_staff_route(
    client, make_user, sign_in, restaurant
):
    sign_in(client, await make_user("owner", role=UserRole.owner,
                                    restaurant=restaurant))

    response = await client.post(
        f"/api/admin/restaurants/{restaurant.id}/menu-imports", files=_upload()
    )

    assert response.status_code == 403
