"""The three shapes, and the difference between submitted and sendable.

⚠️ THE ONE MISTAKE THIS FILE EXISTS TO PREVENT. Meta reviews marketing
templates by hand, so "we submitted it" and "it can be sent" are different
facts separated by hours or days. Every other part of the feature — the quote,
the payment, the send — is downstream of that distinction being right.
"""

from __future__ import annotations

import pytest

from app.marketing import service
from app.marketing.templates import (
    BY_KEY,
    BY_TEMPLATE_NAME,
    FOOTER,
    SHAPES,
    creation_payload,
)
from app.models.marketing_template import MarketingTemplate
from app.models.whatsapp import ChannelProvider, ConnectionStatus, WhatsAppAccount

# ⚠️ NO MODULE-LEVEL `pytestmark = pytest.mark.asyncio` HERE, unlike its
# siblings. `pytest.ini` sets `asyncio_mode = auto`, so the mark is redundant
# everywhere — and on the SYNC tests below it is actively wrong, which pytest
# says out loud. The catalogue checks need no event loop.


# ------------------------------------------------------------- the catalogue


def test_every_shape_has_the_same_variable_layout():
    """⚠️ `{{1}}` NAME, `{{2}}` RESTAURANT, `{{3}}` THE OWNER'S LINE.

    Meta matches parameters to placeholders BY POSITION and has no idea what
    any of them mean, so a shape that ordered them differently would address
    diners by their restaurant's name — silently, and only in production.
    """
    for shape in SHAPES:
        for placeholder in ("{{1}}", "{{2}}", "{{3}}"):
            assert placeholder in shape.body, f"{shape.key} is missing {placeholder}"


def test_no_shape_is_only_placeholders():
    """Meta rejects a template whose body carries no real text of its own."""
    for shape in SHAPES:
        stripped = shape.body
        for placeholder in ("{{1}}", "{{2}}", "{{3}}"):
            stripped = stripped.replace(placeholder, "")
        assert len(stripped.strip()) > 30, f"{shape.key} is mostly placeholders"


def test_shape_keys_and_template_names_are_unique():
    assert len(BY_KEY) == len(SHAPES)
    assert len(BY_TEMPLATE_NAME) == len(SHAPES)


def test_the_creation_payload_carries_an_example_for_every_variable():
    """⚠️ A SUBMISSION WITHOUT EXAMPLES IS REJECTED RATHER THAN QUEUED."""
    for shape in SHAPES:
        payload = creation_payload(shape)
        body = next(c for c in payload["components"] if c["type"] == "BODY")
        assert len(body["example"]["body_text"][0]) == 3
        assert all(body["example"]["body_text"][0])


def test_the_category_is_stated_rather_than_left_to_meta():
    """The category a template is APPROVED under is the one that gets billed."""
    for shape in SHAPES:
        assert creation_payload(shape)["category"] == "MARKETING"


def test_every_shape_tells_the_diner_how_to_stop():
    for shape in SHAPES:
        payload = creation_payload(shape)
        footer = next(c for c in payload["components"] if c["type"] == "FOOTER")
        assert footer["text"] == FOOTER
        assert "STOP" in footer["text"]


def test_render_and_the_send_payload_agree_on_order():
    """⚠️ TWO PLACES SUBSTITUTE THE SAME THREE VALUES, AND THEY MUST MATCH.

    `Shape.render` is what the console previews; `payloads.marketing_template`
    is what Meta actually renders. A disagreement means an owner approves one
    message and their diners receive another.
    """
    from app.channels.payloads import marketing_template

    shape = BY_KEY["offer"]
    preview = shape.render(
        diner_name="Nihar", restaurant_name="Biriyani House", message="20% off"
    )
    sent = marketing_template(
        "919000000001",
        shape.template_name,
        diner_name="Nihar",
        restaurant_name="Biriyani House",
        message="20% off",
    )
    values = [
        p["text"]
        for p in sent["template"]["components"][0]["parameters"]
    ]

    assert values == ["Nihar", "Biriyani House", "20% off"]
    assert preview.index("Nihar") < preview.index("Biriyani House")
    assert preview.index("Biriyani House") < preview.index("20% off")


# ------------------------------------------------------- submitted ≠ sendable


async def _account(db, restaurant, *, provider=ChannelProvider.meta_cloud):
    from app.core import crypto

    account = WhatsAppAccount(
        restaurant_id=restaurant.id,
        provider=provider,
        status=ConnectionStatus.live,
        phone_number_id="pnid-1",
        waba_id="waba-1",
        credentials_encrypted=crypto.encrypt_json({"access_token": "tok"}),
    )
    db.add(account)
    await db.commit()
    return account


@pytest.fixture(autouse=True)
def _crypto(monkeypatch):
    from app.core import crypto
    from app.core.config import settings

    monkeypatch.setattr(settings, "whatsapp_credentials_key", crypto.generate_key())
    crypto.reset_cache()
    yield
    crypto.reset_cache()


async def test_a_pending_template_is_not_sendable(db, restaurant, monkeypatch):
    """⚠️ THE NORMAL OUTCOME OF SUBMISSION, AND IT MUST NOT READ AS SUCCESS."""
    await _account(db, restaurant)

    async def submit(self, waba, token, shape, language="en"):
        return "PENDING", None

    monkeypatch.setattr(
        "app.onboarding.meta.MetaOnboardingProvider.ensure_marketing_template", submit
    )

    rows = await service.ensure_templates(db, restaurant.id)

    assert len(rows) == len(SHAPES)
    assert all(r.status == "PENDING" for r in rows)
    assert await service.sendable(db, restaurant.id) == {}


async def test_an_approved_template_is_sendable(db, restaurant, monkeypatch):
    await _account(db, restaurant)

    async def submit(self, waba, token, shape, language="en"):
        return ("APPROVED", None) if shape.key == "offer" else ("PENDING", None)

    monkeypatch.setattr(
        "app.onboarding.meta.MetaOnboardingProvider.ensure_marketing_template", submit
    )

    await service.ensure_templates(db, restaurant.id)

    assert set(await service.sendable(db, restaurant.id)) == {"offer"}


async def test_a_rejection_reason_is_kept_verbatim(db, restaurant, monkeypatch):
    """Meta's text is an instruction addressed to whoever must fix it."""
    await _account(db, restaurant)

    async def submit(self, waba, token, shape, language="en"):
        return "REJECTED", "Content violates the commerce policy"

    monkeypatch.setattr(
        "app.onboarding.meta.MetaOnboardingProvider.ensure_marketing_template", submit
    )

    rows = await service.ensure_templates(db, restaurant.id)

    assert rows[0].rejection_reason == "Content violates the commerce policy"
    assert rows[0].waiting is False


async def test_an_approval_that_is_later_paused_stops_being_sendable(
    db, restaurant, monkeypatch
):
    """⚠️ META CAN PAUSE A TEMPLATE AND NOT TELL US.

    If the status were written once at submission, the first signal would be a
    failed send — after the restaurant had paid for it.
    """
    await _account(db, restaurant)

    async def submit(self, waba, token, shape, language="en"):
        return "APPROVED", None

    monkeypatch.setattr(
        "app.onboarding.meta.MetaOnboardingProvider.ensure_marketing_template", submit
    )
    await service.ensure_templates(db, restaurant.id)
    assert len(await service.sendable(db, restaurant.id)) == len(SHAPES)

    async def poll(self, waba, token, name):
        return "PAUSED", None

    monkeypatch.setattr(
        "app.onboarding.meta.MetaOnboardingProvider.template_status", poll
    )

    # ⚠️ `force=True` IS WHAT `freeze` USES, and it is the call that matters.
    # An unforced refresh skips APPROVED rows read in the last five minutes —
    # right for a console page load, and wrong for the step that takes money.
    await service.refresh(db, restaurant.id, force=True)

    assert await service.sendable(db, restaurant.id) == {}


async def test_a_page_load_does_not_re_poll_a_fresh_approval(
    db, restaurant, monkeypatch
):
    """⚠️ A GRAPH CALL PER TEMPLATE PER PAGE LOAD IS A SHARED QUOTA SPENT.

    The app-level Graph budget also carries onboarding, sign-in templates and
    flow provisioning. An APPROVED status read seconds ago is not worth another
    round trip — `freeze` forces one at the moment that is.
    """
    await _account(db, restaurant)

    async def submit(self, waba, token, shape, language="en"):
        return "APPROVED", None

    monkeypatch.setattr(
        "app.onboarding.meta.MetaOnboardingProvider.ensure_marketing_template", submit
    )
    await service.ensure_templates(db, restaurant.id)

    polled: list[str] = []

    async def poll(self, waba, token, name):
        polled.append(name)
        return "APPROVED", None

    monkeypatch.setattr(
        "app.onboarding.meta.MetaOnboardingProvider.template_status", poll
    )

    await service.refresh(db, restaurant.id)

    assert polled == [], "a just-read APPROVED template was polled again"


async def test_a_pending_template_is_always_re_polled(db, restaurant, monkeypatch):
    """The throttle must never delay the status somebody is waiting on."""
    await _account(db, restaurant)

    async def submit(self, waba, token, shape, language="en"):
        return "PENDING", None

    monkeypatch.setattr(
        "app.onboarding.meta.MetaOnboardingProvider.ensure_marketing_template", submit
    )
    await service.ensure_templates(db, restaurant.id)

    polled: list[str] = []

    async def poll(self, waba, token, name):
        polled.append(name)
        return "APPROVED", None

    monkeypatch.setattr(
        "app.onboarding.meta.MetaOnboardingProvider.template_status", poll
    )

    await service.refresh(db, restaurant.id)

    assert len(polled) == len(SHAPES)


async def test_submission_is_skipped_without_a_meta_sender(db, restaurant):
    """No WABA, no template. It records nothing rather than half-recording."""
    rows = await service.ensure_templates(db, restaurant.id)

    assert rows == []


async def test_a_graph_failure_does_not_raise_into_the_caller(
    db, restaurant, monkeypatch
):
    """⚠️ PROVISIONING RUNS BESIDE ONBOARDING. A Graph error is a fact to
    record, never a reason an owner cannot finish signing up."""
    await _account(db, restaurant)

    from app.onboarding.meta import OnboardingError

    async def submit(self, waba, token, shape, language="en"):
        raise OnboardingError("graph is unhappy")

    monkeypatch.setattr(
        "app.onboarding.meta.MetaOnboardingProvider.ensure_marketing_template", submit
    )

    rows = await service.ensure_templates(db, restaurant.id)

    assert len(rows) == len(SHAPES)
    assert all(r.status == "PENDING" for r in rows)


async def test_a_retired_shape_is_simply_not_offered(db, restaurant):
    """A row whose key left the catalogue is skipped, not raised on."""
    db.add(
        MarketingTemplate(
            restaurant_id=restaurant.id,
            shape_key="a_shape_we_retired",
            template_name="nokvo_old",
            status="APPROVED",
        )
    )
    await db.commit()

    assert await service.sendable(db, restaurant.id) == {}
