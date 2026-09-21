"""`python -m app.diagnose platform` — can NOKVO's OWN number send?

⚠️ THIS TASK EXISTS BECAUSE NOTHING COULD ANSWER THAT QUESTION. `health_status`
was asked in exactly one place — `_flow_health`, which loops over tenant
`WhatsAppAccount` rows and their cart flows. The platform sender has no tenant
row, so every sign-in code, wallet warning and rider handover went out through a
sender whose health nothing had ever read back.

⚠️ AND THESE TESTS EXIST BECAUSE A DIAGNOSTIC NOBODY HAS EXERCISED REPORTS
WHATEVER IT HAPPENS TO REPORT. Each one below stands up a real failure that has
actually happened to this product and checks that the report NAMES it — an exit
code alone would not distinguish "the template is missing" from "the template is
in the wrong language", and those have different fixes.

The gates, in the order a send falls through them:

    1. a sender is configured at all
    2. `name_status`      APPROVED, or every send is 131037 and nothing else
    3. `health_status`    the WABA behind it — 141006, found live on 2026-09-21
    4. the template       APPROVED on THIS WABA, in THIS language

Every failure here is one this repository has already paid for: the display
number that pointed at Meta's US test line while the id pointed at production,
the sender cutover that orphaned all three templates onto the WABA they came
from, and the `en`/`en_US` mismatch that would have refused both templated
sends wherever they lived.
"""

from __future__ import annotations

import httpx
import pytest

from app.core.config import settings
from app.diagnose import _platform

WABA = "1629716961837594"


# ------------------------------------------------------------ the fake wire


class _Response:
    def __init__(self, payload: dict):
        self._payload = payload

    def json(self) -> dict:
        return self._payload


class _Client:
    """Routed by the most specific substring first.

    ⚠️ `message_templates` IS CHECKED BEFORE THE PHONE ID. The two URLs are
    built from different ids today, so order does not matter — but a fake that
    depends on that is a fake that answers the wrong call the day somebody
    stores the WABA id in the phone-number field.
    """

    def __init__(self, routes: list[tuple[str, dict]]):
        self._routes = routes
        self.calls: list[str] = []

    async def __aenter__(self) -> "_Client":
        return self

    async def __aexit__(self, *exc) -> bool:
        return False

    async def get(self, url, params=None, headers=None) -> _Response:
        self.calls.append(url)
        for fragment, payload in self._routes:
            if fragment in url:
                return _Response(payload)
        raise AssertionError(f"unstubbed Graph call: {url}")


@pytest.fixture
def wire(monkeypatch):
    """⚠️ PATCHED ON `httpx`, NOT ON `app.diagnose`.

    Every task in that file imports its dependencies INSIDE the function —
    deliberately, so a diagnostic cannot slow the app's import — which means
    the module attribute is re-read at call time and patching the diagnose
    module does nothing at all. The same lesson `test_diagnose_riders` records
    for `SessionLocal`.
    """

    def _install(*routes: tuple[str, dict]) -> _Client:
        client = _Client(list(routes))
        monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **k: client)
        return client

    return _install


@pytest.fixture(autouse=True)
def _a_configured_sender(monkeypatch):
    """A healthy deployment by default, so each test is about its own gate."""
    monkeypatch.setattr(settings, "platform_phone_number_id", "1288601484342062")
    monkeypatch.setattr(settings, "platform_access_token", "tok")
    monkeypatch.setattr(settings, "platform_display_number", "917816002797")
    monkeypatch.setattr(settings, "whatsapp_login_template", "nokvo_login_code")
    monkeypatch.setattr(settings, "whatsapp_login_template_language", "en_US")
    monkeypatch.setattr(settings, "self_delivery_template", "nokvo_rider_handover")
    monkeypatch.setattr(settings, "self_delivery_template_language", "en_US")
    monkeypatch.setattr(settings, "wallet_low_template", "nokvo_wallet_low")
    monkeypatch.setattr(settings, "wallet_low_template_language", "en_US")


def _phone(**over) -> dict:
    node = {
        "display_phone_number": "+91 78160 02797",
        "verified_name": "NOKVO Dine",
        "name_status": "APPROVED",
        "quality_rating": "GREEN",
        "health_status": {
            "can_send_message": "AVAILABLE",
            "entities": [
                {"entity_type": "PHONE_NUMBER", "id": "pn", "can_send_message": "AVAILABLE"},
                {"entity_type": "WABA", "id": WABA, "can_send_message": "AVAILABLE"},
                {"entity_type": "BUSINESS", "id": "biz", "can_send_message": "AVAILABLE"},
                {"entity_type": "APP", "id": "app", "can_send_message": "AVAILABLE"},
            ],
        },
    }
    node.update(over)
    return node


def _t(name: str, status: str = "APPROVED", language: str = "en_US") -> dict:
    return {"name": name, "status": status, "language": language,
            "category": "UTILITY"}


def _all_three() -> dict:
    return {"data": [_t("nokvo_login_code"), _t("nokvo_rider_handover"),
                     _t("nokvo_wallet_low")]}


async def _run(capsys) -> tuple[int, str]:
    code = await _platform()
    return code, capsys.readouterr().out


# --------------------------------------------------------------- gate 1


async def test_no_sender_says_what_the_product_does_instead(capsys, monkeypatch):
    """⚠️ UNSET IS A STATE, NOT A CRASH, and the three paths diverge: sign-in
    falls back to the restaurant's own number, the other two refuse. A report
    that only said "unset" would leave somebody guessing which."""
    monkeypatch.setattr(settings, "platform_phone_number_id", "")

    code, out = await _run(capsys)

    assert code == 1
    assert "no number of its own" in out
    assert "falls back to the restaurant's own number" in out
    assert "refuse to send at all" in out


# --------------------------------------------------------------- gate 2


async def test_a_name_under_review_is_named_with_its_error_code(capsys, wire):
    """The 131037 outage: a number stuck at PENDING_REVIEW refuses every send
    and there is no other symptom anywhere."""
    wire(("message_templates", _all_three()),
         ("graph.facebook.com", _phone(name_status="PENDING_REVIEW")))

    code, out = await _run(capsys)

    assert code == 1
    assert "PENDING_REVIEW" in out
    assert "131037" in out


async def test_available_without_review_can_send(capsys, wire):
    """⚠️ NOT EVERY SENDING NUMBER IS `APPROVED`. Treating that as the only
    acceptable value would report a perfectly working sender as broken."""
    wire(("message_templates", _all_three()),
         ("graph.facebook.com", _phone(name_status="AVAILABLE_WITHOUT_REVIEW")))

    code, out = await _run(capsys)

    assert code == 0
    assert "131037" not in out


# --------------------------------------------------------------- gate 3


async def test_a_blocked_waba_names_the_billing_error_and_its_fix(capsys, wire):
    """The live 2026-09-21 state, and the one §116 recorded ten days earlier:
    the flow is healthy and the account cannot send it. Not a line of code in
    this repository — which is exactly why the report has to say so."""
    blocked = _phone()
    blocked["health_status"]["can_send_message"] = "BLOCKED"
    blocked["health_status"]["entities"][1] = {
        "entity_type": "WABA",
        "id": WABA,
        "can_send_message": "BLOCKED",
        "errors": [{
            "error_code": 141006,
            "error_description": "There is an error with the payment method. "
                                 "This will block business initiated conversations.",
            "possible_solution": "Please add a new payment method to the account.",
        }],
    }
    wire(("message_templates", _all_three()), ("graph.facebook.com", blocked))

    code, out = await _run(capsys)

    assert code == 1
    assert "141006" in out
    assert "payment method" in out
    assert "WABA is BLOCKED" in out


async def test_a_blocked_waba_still_gets_its_templates_read(capsys, wire):
    """⚠️ THE REPORT MUST NOT STOP AT THE FIRST FAULT. Billing and template
    approval are fixed by different people in different places; finding one and
    returning would send somebody to Meta twice."""
    blocked = _phone()
    blocked["health_status"]["entities"][1]["can_send_message"] = "BLOCKED"
    blocked["health_status"]["entities"][1]["errors"] = [
        {"error_code": 141006, "error_description": "payment method",
         "possible_solution": "add one"}
    ]
    wire(("message_templates",
          {"data": [_t("nokvo_login_code", status="PENDING")]}),
         ("graph.facebook.com", blocked))

    code, out = await _run(capsys)

    assert code == 1
    assert "141006" in out
    assert "PENDING" in out


# --------------------------------------------------------------- gate 4


async def test_a_template_left_on_the_old_waba_reads_as_missing(capsys, wire):
    """⚠️ THE CUTOVER FAILURE. A template belongs to a WABA, not to a business,
    so moving the sender on 2026-09-21 orphaned all three onto the WABA they
    came from. Meta answers a missing-template refusal, not a billing one."""
    wire(("message_templates",
          {"data": [_t("nokvo_rider_handover"), _t("nokvo_wallet_low")]}),
         ("graph.facebook.com", _phone()))

    code, out = await _run(capsys)

    assert code == 1
    assert "MISSING" in out
    assert "nokvo_login_code" in out
    assert "left it behind" in out


async def test_the_wrong_language_is_not_reported_as_missing(capsys, wire,
                                                             monkeypatch):
    """⚠️ THE TWO FAILURES ARE DIFFERENT AND THE FIXES ARE DIFFERENT. `en`
    against an `en_US` template is a different translation as far as Meta is
    concerned and is refused exactly as hard — but the answer is a settings
    change, not a template submission. The report prints the languages that DO
    exist, which is the actionable half."""
    monkeypatch.setattr(settings, "whatsapp_login_template_language", "en")
    wire(("message_templates", _all_three()), ("graph.facebook.com", _phone()))

    code, out = await _run(capsys)

    assert code == 1
    assert "WRONG LANGUAGE" in out
    assert "en_US" in out
    assert "MISSING" not in out


async def test_a_template_still_in_review_is_named(capsys, wire):
    """A recreated template re-enters review, and an owner cannot sign in to
    the console until this one clears — the first thing a new restaurant does."""
    wire(("message_templates",
          {"data": [_t("nokvo_login_code", status="PENDING"),
                    _t("nokvo_rider_handover"), _t("nokvo_wallet_low")]}),
         ("graph.facebook.com", _phone()))

    code, out = await _run(capsys)

    assert code == 1
    assert "PENDING" in out
    assert "cannot be sent until Meta approves it" in out


async def test_only_the_templates_this_deployment_names_are_checked(capsys, wire,
                                                                    monkeypatch):
    """A WABA carries whatever it carries. Reporting on templates this code
    never sends through would train somebody to skim the list."""
    monkeypatch.setattr(settings, "self_delivery_template", "")
    monkeypatch.setattr(settings, "wallet_low_template", "")
    wire(("message_templates",
          {"data": [_t("nokvo_login_code"), _t("someone_elses_template",
                                               status="REJECTED")]}),
         ("graph.facebook.com", _phone()))

    code, out = await _run(capsys)

    assert code == 0
    assert "someone_elses_template" not in out


# ------------------------------------------------- the link, and the token


async def test_the_link_and_the_sender_being_different_numbers_is_named(
    capsys, wire, monkeypatch
):
    """⚠️ THE +1 555 FAULT. `platform-display-number` is what a diner taps and
    is stored separately from the opaque id, so the two can disagree in silence
    — and for this product's whole life they did, sending every handoff to
    Meta's US test line while the id pointed at production."""
    monkeypatch.setattr(settings, "platform_display_number", "15551974355")
    wire(("message_templates", _all_three()), ("graph.facebook.com", _phone()))

    code, out = await _run(capsys)

    assert code == 1
    assert "DIFFERENT NUMBERS" in out
    assert "15551974355" in out
    assert "917816002797" in out


async def test_a_190_names_both_faults_that_wear_that_code(capsys, wire):
    """An ordinary 24-hour expiry and "this needs a System User token" are the
    same code, and refreshing does not fix the second."""
    wire(("graph.facebook.com",
          {"error": {"code": 190, "message": "Invalid OAuth access token"}}))

    code, out = await _run(capsys)

    assert code == 1
    assert "190" in out
    assert "System User" in out


async def test_a_healthy_sender_says_so_without_qualification(capsys, wire):
    wire(("message_templates", _all_three()), ("graph.facebook.com", _phone()))

    code, out = await _run(capsys)

    assert code == 0
    assert "The platform sender can send" in out
    assert "⚠️" not in out
