"""The published policies: that they are readable, and that they say the thing
the rest of the system depends on them saying.

⚠️ THE LAST TWO TESTS ARE NOT DOCUMENTATION TESTS. `settings.taste_graph_enabled`
was held at False for weeks with the comment "it stays off until the privacy
policy the App Review submission points at describes preference sharing between
businesses", and README §26 makes the consent TEXT the agreement. The flag is
now True. What makes that lawful is a specific claim about the content of a
markdown file, and nothing enforced it until here.
"""

from __future__ import annotations

import pytest
from httpx import AsyncClient

from app.api.legal import DOCUMENTS, BY_SLUG
from app.legal import FALLBACK_POLICY_URL, policy_link

# No `pytestmark = pytest.mark.asyncio`: `pytest.ini` sets `asyncio_mode = auto`,
# and this module mixes async HTTP tests with synchronous ones for
# `policy_link()`. A module-level mark lands on the sync ones too and warns.


async def test_the_index_lists_every_document(client: AsyncClient):
    rows = (await client.get("/api/legal")).json()

    assert {row["slug"] for row in rows} == set(BY_SLUG)
    assert {row["audience"] for row in rows} == {"customer", "restaurant"}


@pytest.mark.parametrize("slug", sorted(BY_SLUG), ids=lambda s: s)
async def test_every_document_loads(client: AsyncClient, slug: str):
    """A declared document with no file behind it is a 503 in production and a
    dead link in a WhatsApp Flow. `DOCUMENTS` is hand-written, so this is the
    check that an entry was added with its file."""
    body = (await client.get(f"/api/legal/{slug}")).json()

    assert body["slug"] == slug
    assert body["version"]
    assert body["markdown"].startswith("# NOKVO Dine —")
    # The front matter is metadata for us, not for the reader.
    assert "---\nversion:" not in body["markdown"]
    assert len(body["markdown"]) > 4_000


async def test_an_unknown_document_names_what_exists(client: AsyncClient):
    """A public documentation surface; guiding a typo costs nothing."""
    r = await client.get("/api/legal/privacy")

    assert r.status_code == 404
    assert "customer-privacy" in r.json()["detail"]


async def test_a_stranger_can_read_them(client: AsyncClient):
    """No cookie is set on this client, which is the whole point."""
    assert (await client.get("/api/legal/customer-privacy")).status_code == 200


async def test_the_restaurant_agreement_is_not_served_here(client: AsyncClient):
    """It is signed, not published. `app/api/terms.py` owns it, and a second
    route returning the same text is how two copies of a contract diverge."""
    assert "terms" not in BY_SLUG
    assert (await client.get("/api/legal/terms")).status_code == 404


def _prose(markdown: str) -> str:
    """Document text with markdown's line furniture taken out.

    ⚠️ **BLOCKQUOTE MARKERS, NOT JUST WHITESPACE.** Every version's
    what-changed note is a `>` block, so a phrase wrapping inside one has a
    `>` sitting in the middle of it — `" ".join(raw.split())` alone turns
    "called it\n>    the service charge" into "called it > the service
    charge", and an assertion about the sentence fails for a reason that has
    nothing to do with the sentence.

    Same motive as the whitespace-insensitivity already here: where a line
    happens to wrap is a formatting detail, and a test that breaks on a reflow
    teaches people to reflow less.
    """
    lines = [line.lstrip().removeprefix(">").strip() for line in markdown.splitlines()]
    return " ".join(" ".join(lines).split())


# ------------------------------------------------- what the consent rests on

#: ⚠️ **THESE ARE THE VERSIONS CASHFREE WAS SHOWN.** Bumping one here is not a
#: test edit — a payment aggregator onboards a merchant partly on its published
#: refund policy, so a version that changes what is refunded has to be
#: re-submitted to them. `customer-terms` moved to v3 on 2026-09-21; until
#: Cashfree has the new document, what they hold and what a diner reads differ.
#:
#: ⚠️ **v4 (2026-10-03) CHANGED WHAT IS REFUNDED AND THEREFORE OWES CASHFREE A
#: RE-SUBMISSION.** A pre-acceptance cancellation on a kitchen that bears the
#: platform fee is now refunded IN FULL, where v3 said the ₹7.50 is retained.
#: The change is in the diner's favour, which is why it needed no notice period
#: — it is not why it needs no re-submission.
#:
#: ⚠️ **AND v5 (2026-10-03) CHANGES IT AGAIN, IN THE SAME DIRECTION.** §187 made
#: the fee on a collection ₹5, so the amount retained on a diner's cancellation
#: of a collection is ₹5 rather than ₹7.50 — a smaller retention than either
#: document Cashfree holds describes.
#:
#: ⚠️ **AND v6 (2026-10-04) ADDS A WHOLE ORDERING MODE WITH A REFUND RULE OF ITS
#: OWN.** §9.3 says a round nobody paid for is cancelled when the staff close
#: the table. It costs a diner nothing — there is nothing to refund on an order
#: that was never paid — so it does not change what is refunded in the sense
#: Cashfree onboards on; what it changes is how many documents behind they are.
#: **v6 is what has to be submitted, and this is still an outstanding action,
#: not a finished one.** Their copy understating what we refund is the harmless
#: direction and not an excuse for leaving it.
@pytest.mark.parametrize("slug,version", [
    ("customer-terms", "v6"), ("customer-privacy", "v3"),
    ("restaurant-privacy", "v2"),
])
async def test_cashfree_versions_are_published(client, slug, version):
    body = (await client.get(f"/api/legal/{slug}")).json()
    assert body["version"] == version
    assert "Cashfree Payments India Private Limited" in body["markdown"].replace("\n", " ")


async def test_customer_refund_terms_say_who_ended_the_order(client):
    """The document splits the fee by WHO cancelled, and has to say both halves
    out loud — the half we keep and the half we do not. A terms page that only
    mentions the retention reads as a fee grab; one that only mentions the
    refund is what `refundable_paise` would contradict."""
    raw = (await client.get("/api/legal/customer-terms")).json()["markdown"]
    # Whitespace-insensitive: where a sentence happens to wrap is a formatting
    # detail, and a test that breaks on a reflow teaches people to reflow less.
    body = " ".join(raw.split())
    assert "rejected by the Restaurant" in body
    assert "including the platform fee**, is refunded" in body
    # ⚠️ **THE RETAINED HALF NAMES BOTH AMOUNTS SINCE §187.** "Except the
    # platform fee" alone is true and useless: a diner cancelling a collection
    # wants to know it is ₹5 they are forfeiting, not the ₹7.50 the rest of the
    # document mentions. `refundable_paise` retains what the order was actually
    # charged, so the document has to be able to describe both.
    assert "**except the platform fee you were charged**" in body
    assert "₹7.50 on a delivery, ₹5 on a collection" in body
    # The wording this replaced, and the wording it must not become.
    assert "**non-refundable** once" not in body
    assert "**60 minutes**" in body


async def test_customer_terms_cover_a_fee_the_restaurant_bore(client):
    """⚠️ THE CLAUSE §185 MADE NECESSARY, AND THE REASON v4 EXISTS.

    v3 said the ₹7.50 "is shown to you before you confirm" and that a diner's
    cancellation is refunded "except the ₹7.50". Both are false at a kitchen
    that pays the fee itself — it is never shown, and the refund is full. A
    published document that misdescribes a charge is the gap
    `c7e2b95f8d41` records about tax invoices, in the other direction.
    """
    body = _prose((await client.get("/api/legal/customer-terms")).json()["markdown"])
    # Not charged, and not shown.
    assert "not added to your total and is not shown to you" in body
    # And refunded in full rather than docked a fee that was never theirs.
    assert "everything you paid is refunded" in body
    # ⚠️ THE OLD NAME IS NOW GONE ENTIRELY, AND ZERO IS THE RIGHT NUMBER HERE.
    # v4 kept it exactly once, in its own what-changed note, because v4 WAS the
    # rename and a diner comparing it against v3 had to see that a line had been
    # renamed rather than introduced. v5 renames nothing, so the note has no
    # reason to mention a term retired two versions ago — carrying the sentence
    # forward out of habit would reintroduce the old name into the document that
    # was supposed to have finished with it.
    assert body.count("service charge") == 0
    assert "platform fee" in body


async def test_the_customer_terms_price_a_collection_lower(client):
    """⚠️ THE CLAUSE §187 MADE NECESSARY, AND THE REASON v5 EXISTS.

    v4 said "A ₹7.50 platform fee per order" and described an ordering flow in
    which a diner always gives a delivery address. Both were false of a
    collection the moment the cheaper fee shipped — the first by ₹2.50, the
    second since §169 — and `app/cart/service.py` charges ₹5 whatever this
    document says. A published document that misquotes a charge is the gap
    `c7e2b95f8d41` records about tax invoices, and §186 is the entry that
    promised not to leave it open again.
    """
    body = _prose((await client.get("/api/legal/customer-terms")).json()["markdown"])

    # Both figures, each tied to how the order reaches the diner.
    assert "You collect** it from the Restaurant yourself | **₹5**" in body
    assert "**delivers** it to you | **₹7.50**" in body
    # And why, stated rather than left as an unexplained difference.
    assert "no delivery to price, no courier to dispatch" in body
    # Collection exists in the document at all, which it did not in v4.
    assert "Orders you collect yourself" in body
    assert "no delivery charge" in body


async def test_the_customer_terms_cover_ordering_from_a_table(client):
    """⚠️ THE CLAUSE §190 MADE NECESSARY, AND THE REASON v6 EXISTS.

    A shared basket raises three questions no earlier version had to answer, and
    all three are things a diner will actually hit: who may remove somebody
    else's dish, who is paying when one person taps, and what happens to a round
    nobody paid for when the staff close the table. A document that described
    dine-in's price and not its sharing would be the half that is easy to write.
    """
    body = _prose((await client.get("/api/legal/customer-terms")).json()["markdown"])

    # No fee at all, which is the diner-facing half of §190's commercial term.
    assert "You eat in**, at a table in the Restaurant | **nothing" in body
    assert "you are not charged a platform fee at all" in body
    # The shared basket, said plainly rather than implied.
    assert "ordering into the same basket" in body
    assert "anyone at the table can also change or remove anything in it" in body
    # And what closing the table does to a round nobody paid for.
    assert "closing the table" in body and "cancels that round" in body
    # No minimum, so a second round can be one coffee.
    assert "no minimum order applies" in body


async def test_the_retained_fee_takes_effect_with_notice(client):
    """Section 15 promises notice before a material change. Retaining a charge
    that v2 refunded is material, so the effective date must be in the document
    and must match the date the code starts retaining it."""
    from app.orders.payments import SERVICE_FEE_RETAINED_FROM

    body = (await client.get("/api/legal/customer-terms")).json()["markdown"]
    assert "Effective 28 September 2026" in body
    assert (SERVICE_FEE_RETAINED_FROM.year, SERVICE_FEE_RETAINED_FROM.month,
            SERVICE_FEE_RETAINED_FROM.day) == (2026, 9, 28)


async def test_new_restaurant_agreement_keeps_previous_versions_on_disk(client):
    from pathlib import Path
    from app.models.terms import CURRENT_VERSION
    from app.api import terms

    assert CURRENT_VERSION == "v8"
    directory = Path(terms.__file__).resolve().parent.parent / "legal" / "terms"
    for version in ("v1", "v2", "v3", "v4", "v5", "v6", "v7", "v8"):
        assert (directory / f"{version}.md").exists()
    assert "Easy Split" in (directory / "v3.md").read_text()

    # ⚠️ **v3 STILL SAYS WHAT IT SAID, AND THAT IS THE POINT OF THE CHECK.**
    # §175 needed the price clause changed; changing it IN v3 would have
    # rewritten what every past accepter agreed to. The fixed ₹7,500 is
    # therefore still in v3 and must stay there, and must NOT be in v4.
    assert "₹7,500 per month" in (directory / "v3.md").read_text()
    assert "₹7,500 per month" not in (directory / "v4.md").read_text()

    # ⚠️ AND v4 STILL SAYS WHAT IT SAID, FOR THE SAME REASON ONE VERSION LATER.
    # §182 needed §12's termination clauses changed; changing them IN v4 would
    # have rewritten the agreement of everybody who signed before the Cancel
    # plan button existed. So v4 must NOT mention it, and v5 must.
    v4, v5 = (directory / "v4.md").read_text(), (directory / "v5.md").read_text()
    assert "Cancel plan" not in v4
    assert "deleted automatically" not in v4
    assert "Cancel plan in Settings" in v5
    assert "deleted automatically" in v5

    # ⚠️ AND v5 STILL SAYS WHAT IT SAID, ONE VERSION LATER AGAIN. §185 gave the
    # restaurant a choice about who pays the ₹7.50 and §186 renamed it; making
    # either change IN v5 would have rewritten the agreement of everybody who
    # signed when the diner always paid it and it was always called the service
    # charge. So v5 must still say the diner pays it, under the old name, and
    # v6 must carry the choice.
    v6 = (directory / "v6.md").read_text()
    assert "service\ncharge per order**, which is NOKVO's" in v5
    assert "It is shown to the diner before they confirm." in v5
    assert "You choose who pays it" not in v5
    assert "You choose who pays it" in v6
    assert "not added to the diner's\ntotal and is not shown to them" in v6
    # v6 carries the whole §182 termination text forward rather than dropping it.
    assert "Cancel plan in Settings" in v6
    assert "deleted automatically" in v6
    # And the negotiated-price template survives — v6 is a template, like v4/v5.
    for placeholder in ("{{monthly}}", "{{term}}", "{{contract}}"):
        assert placeholder in v6

    # ⚠️ AND v6 STILL SAYS WHAT IT SAID, ONE VERSION LATER AGAIN — this time
    # after a single day. §187 made a collection cheaper; making that change IN
    # v6 would have rewritten the agreement of anybody who signed it in the hours
    # it was the current version, and "nobody had signed it yet" is a claim about
    # a production table that no test here can check. So v6 must still quote one
    # fee for every order, and v7 must carry both.
    v7 = (directory / "v7.md").read_text()
    assert "**₹7.50 platform fee per order**" in v6
    assert "₹5" not in v6
    assert "**₹7.50 platform fee per order**" not in v7
    assert "| **Collected** by the diner from your premises | **₹5** |" in v7
    # The choice from §185 survives the change rather than being replaced by it,
    # and it stays ONE choice: a kitchen does not get to bear the fee on
    # collections and pass it on deliveries.
    assert "You choose who pays it" in v7
    assert "one answer for your whole kitchen" in v7
    # v7 carries §182's termination text and the price template forward too.
    assert "Cancel plan in Settings" in v7
    assert "deleted automatically" in v7
    for placeholder in ("{{monthly}}", "{{term}}", "{{contract}}"):
        assert placeholder in v7

    # ⚠️ AND v7 STILL SAYS WHAT IT SAID, ONE VERSION LATER AGAIN. §190 made a
    # table an order surface, which changed the fee's UNIT — "once per sitting"
    # rather than per order — and took one choice away from the restaurant for
    # the first time in eight versions. Making either change IN v7 would have
    # rewritten the agreement of everybody who signed when every fee was per
    # order and who paid it was always theirs to choose.
    v8 = (directory / "v8.md").read_text()
    assert "once per sitting" not in v7
    assert "Eaten in" not in v7
    assert "once per sitting" in v8
    assert "| **Eaten in**, at a table in your premises | **₹5** | **once per sitting** |" in v8
    # The choice survives for the two modes it still applies to, and is
    # explicitly withdrawn for the third.
    assert "You choose who pays it on delivery and collection" in v8
    assert "On dine-in, you always pay it" in v8
    # And v8 carries §182's termination text and the price template forward.
    assert "Cancel plan in Settings" in v8
    assert "deleted automatically" in v8
    for placeholder in ("{{monthly}}", "{{term}}", "{{contract}}"):
        assert placeholder in v8


async def test_the_privacy_policy_describes_cross_restaurant_sharing(
    client: AsyncClient,
):
    """⚠️ `taste_graph_enabled` IS TRUE, AND THIS IS WHAT MAKES THAT DEFENSIBLE.

    The tick at checkout reads "I accept the Terms and Privacy Policy" and sits
    directly under a link to this document. README §26 makes the consent text
    the agreement, so a policy that did not describe preference sharing between
    businesses would leave the tick meaning nothing.
    """
    markdown = (await client.get("/api/legal/customer-privacy")).json()["markdown"]
    lowered = markdown.lower()

    assert "cross-restaurant preference sharing" in lowered
    # The two tiers, and that the second is separately consented.
    assert "within one restaurant" in lowered
    assert "across restaurants" in lowered
    assert "never pre-ticked" in lowered
    # What crosses, and what does not.
    assert "what never crosses" in lowered
    # The withdrawal route the bot actually implements.
    assert "forget me" in lowered


async def test_forget_me_is_documented_where_a_diner_will_look(
    client: AsyncClient,
):
    """`app/taste/consent.py` promises "Reply FORGET ME any time to erase it"
    in a WhatsApp message. A promise made in a message needs a page behind it."""
    deletion = (await client.get("/api/legal/customer-deletion")).json()["markdown"]

    assert "FORGET ME" in deletion
    # And that it is immediate and hard, which is what the code actually does.
    assert "hard delete" in deletion.lower()
    # And honest about what it does not reach.
    assert "does **not** delete" in deletion


async def test_the_deletion_policies_are_honest_about_tax_retention(
    client: AsyncClient,
):
    """Both promise erasure they can deliver and name the record they cannot.
    A policy promising to delete a GST invoice is a policy that will be broken
    the first time somebody asks."""
    for slug in ("customer-deletion", "restaurant-deletion"):
        markdown = (await client.get(f"/api/legal/{slug}")).json()["markdown"]
        assert "8 years" in markdown, slug
        assert "gst" in markdown.lower(), slug


# ------------------------------------------------------------ the Flow's link


def test_policy_link_resolves_against_the_deployment(monkeypatch):
    """⚠️ A HARDCODED ABSOLUTE DEFAULT WOULD EVENTUALLY SEND A PRODUCTION DINER
    TO A TEST DEPLOYMENT'S POLICY."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "policy_url", "/legal")
    monkeypatch.setattr(settings, "public_base_url", "https://dine.nokvo.org/")
    assert policy_link() == "https://dine.nokvo.org/legal"


def test_policy_link_honours_an_absolute_override(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "policy_url", "https://elsewhere.example/p")
    monkeypatch.setattr(settings, "public_base_url", "https://dine.nokvo.org")
    assert policy_link() == "https://elsewhere.example/p"


def test_policy_link_never_returns_a_bare_path(monkeypatch):
    """An `EmbeddedLink` to a relative path opens nothing, and it sits directly
    above a required consent tick."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "public_base_url", "")
    for configured in ("/legal", "", "legal"):
        monkeypatch.setattr(settings, "policy_url", configured)
        assert policy_link() == FALLBACK_POLICY_URL

    monkeypatch.setattr(settings, "public_base_url", "https://dine.nokvo.org")
    for configured in ("/legal", "", "legal"):
        monkeypatch.setattr(settings, "policy_url", configured)
        assert policy_link().startswith("https://")


def test_the_flow_sends_the_resolved_link(monkeypatch):
    """The Flow reads `policy_link()`, not the raw setting — so a deployment
    with a path-shaped `POLICY_URL` renders a link that opens."""
    from types import SimpleNamespace

    from app.core.config import settings
    from app.chat import flow

    monkeypatch.setattr(settings, "policy_url", "/legal")
    monkeypatch.setattr(settings, "public_base_url", "https://dine.nokvo.org")

    totals = SimpleNamespace(subtotal_paise=26_000, service_paise=750, total_paise=26_750)
    built = flow.screen_data([], totals, [], taste_consented=False)

    assert built["data"]["policy_url"] == "https://dine.nokvo.org/legal"


def test_every_declared_document_has_a_file():
    """Cheap, and it fails at import time in CI rather than at 503 in Bombay."""
    from app.api.legal import _read

    for doc in DOCUMENTS:
        assert _read(doc).startswith("#"), doc.slug


# ------------------------------------------- the other WhatsApp checkout path


def _address(id_: int, label: str):
    from types import SimpleNamespace

    return SimpleNamespace(id=id_, label=label, raw=label, line=f"{label} line")


@pytest.mark.parametrize(
    "saved",
    [
        pytest.param([], id="nothing-saved-plain-text"),
        pytest.param([_address(1, "Home")], id="one-saved-buttons"),
        pytest.param([_address(1, "Home"), _address(2, "Work")], id="several-list"),
    ],
)
def test_every_chat_checkout_shape_carries_the_policy_link(monkeypatch, saved):
    """⚠️ THE CART FLOW IS NOT THE ONLY WAY A DINER CHECKS OUT.

    `CartFlow.offer()` returns `None` for four reasons (README §68) and all four
    drop to this chat path. Before the link was added here, which document a
    diner had seen depended on whether a Meta provisioning call had succeeded
    weeks earlier — the Flow showed the terms and the fallback showed nothing.

    `ask_for_address` has three shapes because WhatsApp has three, so the link
    has to be asserted on all three: one of them missing it is the same hole,
    only narrower.
    """
    from app.chat import render
    from app.core.config import settings

    monkeypatch.setattr(settings, "policy_url", "/legal")
    monkeypatch.setattr(settings, "public_base_url", "https://dine.nokvo.org")

    payload = render.ask_for_address(saved)
    body = (
        payload["text"]["body"]
        if payload["type"] == "text"
        else payload["interactive"]["body"]["text"]
    )

    assert "https://dine.nokvo.org/legal" in body
    assert "terms and privacy policy" in body


def test_the_chat_path_and_the_flow_open_the_same_document(monkeypatch):
    """One document, whichever way a diner got to checkout."""
    from types import SimpleNamespace

    from app.chat import flow, render
    from app.core.config import settings

    monkeypatch.setattr(settings, "policy_url", "/legal")
    monkeypatch.setattr(settings, "public_base_url", "https://dine.nokvo.org")

    totals = SimpleNamespace(subtotal_paise=26_000, service_paise=750, total_paise=26_750)
    in_flow = flow.screen_data([], totals, [], taste_consented=False)["data"]["policy_url"]
    in_chat = render.ask_for_address([])["text"]["body"]

    assert in_flow in in_chat


def test_the_chat_path_does_not_grant_the_taste_permission(monkeypatch):
    """⚠️ TERMS BY PLACING THE ORDER, TASTE ONLY BY THE FLOW'S TICK.

    A chat message has no checkbox. That is fine for terms of service — the
    customer terms say submitting the order is the acceptance — and it is not
    fine for cross-restaurant preference sharing, which DPDP requires to be
    specific, unbundled and affirmative. The chat prompt must therefore say
    nothing that could be read as asking for it.
    """
    from app.chat import render
    from app.core.config import settings

    monkeypatch.setattr(settings, "public_base_url", "https://dine.nokvo.org")
    body = render.ask_for_address([])["text"]["body"].lower()

    assert "remember what i like" not in body
    assert "other nokvo restaurants" not in body


async def test_the_deletion_policy_describes_the_automatic_purge(client):
    """⚠️ **A SCHEDULED HARD DELETE THAT NO PUBLISHED POLICY MENTIONS IS THE
    WRONG HALF OF A PROMISE.** README §182 made deletion something that happens
    on its own, 30 days after a term ends, with nobody pressing anything. v1 of
    this policy said deletion was only ever an email request a person carried
    out and completed within 30 days — true until it was not.

    This is not a documentation test. It is what stops the code and the
    undertaking drifting apart, the same job
    `test_the_privacy_policy_describes_cross_restaurant_sharing` does for
    consent.
    """
    from app.billing.cancellation import PURGE_AFTER

    body = (await client.get("/api/legal/restaurant-deletion")).json()["markdown"]

    assert "Cancel plan" in body
    assert "deleted automatically" in body
    # The number in the document and the number in the code are the same number.
    assert f"{PURGE_AFTER.days} days" in body
    # ⚠️ AND THE CLOCK'S STARTING POINT IS STATED, because "30 days after
    # cancellation" and "30 days after the term ends" are months apart on a
    # 6-month plan, and the second one is the truth.
    assert "not from the day you press" in body
    # The way out has to be in the document too.
    assert "change your mind" in body


async def test_the_deletion_policy_still_refuses_to_delete_tax_invoices(client):
    """⚠️ THE PROMISE THE RETENTION CHANGE EXISTS TO KEEP. `invoices` cascaded
    with the restaurant until §182 — so an unattended purge would have broken
    this paragraph every time it ran."""
    body = (await client.get("/api/legal/restaurant-deletion")).json()["markdown"]

    assert "cannot be deleted on request" in body
    assert "8 years" in body
