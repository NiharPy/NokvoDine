"""`/api/legal/*` — the policies, readable by anyone.

WHY THIS IS SEPARATE FROM `app/api/terms.py`. That module owns the restaurant
AGREEMENT: a versioned contract with an acceptance record, a single-use token
link, and a row in `terms_acceptances` naming who accepted what and when. This
one owns documents that are **published rather than signed** — the customer
terms, both privacy policies, both deletion policies. They have versions and
effective dates, and nothing accepts them by token.

Folding them into `terms.py` would have meant one router where half the routes
mint acceptance links and half do not, and `CURRENT_VERSION` meaning two
different things.

⚠️ THE CUSTOMER PRIVACY POLICY IS LOAD-BEARING, NOT DECORATION.
`app/core/config.py:policy_url` is the link on the address screen of the cart
Flow, immediately above the tick that says "I accept the Terms and Privacy
Policy" — and README §26 makes the consent TEXT the agreement. The document
this serves has to describe cross-restaurant preference sharing, or the tick
beside it means nothing and `taste_graph_enabled` is switched on against a
consent nobody actually gave.

⚠️ PUBLIC, AND NECESSARILY SO. A privacy policy behind a login is not a privacy
policy: Meta requires a reachable URL for App Review, a diner reads it at
checkout before they have any account at all, and a restaurant's lawyer should
be able to open it without asking us for access. It is on the same footing as
`GET /api/terms`, which `tests/api/test_route_authz.py` already argues for.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path as PathParam, status
from pydantic import BaseModel

from app.core.ratelimit import SlidingWindow, limiter

log = logging.getLogger("nokvo.api.legal")


@dataclass(frozen=True, slots=True)
class Document:
    """One published policy.

    `directory` is the folder under `app/legal/`, `version` the file inside it.
    Both are written out rather than discovered by globbing the directory: a
    document becomes live because somebody added it here, not because a file
    landed in a folder. That is the difference between publishing and deploying.
    """

    slug: str
    title: str
    audience: str
    directory: str
    version: str


#: Every document this router will serve. `terms` is deliberately absent — the
#: restaurant agreement is served by `app/api/terms.py`, which also records who
#: accepted it, and a second route returning the same text from a different
#: module is how two copies of a contract start to disagree.
DOCUMENTS: tuple[Document, ...] = (
    Document(
        slug="customer-terms",
        title="Customer Terms of Service",
        audience="customer",
        directory="customer-terms",
        # v3 retained the ₹7.50 when the DINER cancels. v2 refunded it in every
        # pre-delivery case, so that was a material change and §15 required
        # notice: it is dated 28 Sep 2026, and
        # `payments.SERVICE_FEE_RETAINED_FROM` is the same instant, because §15
        # also promises that the version in force when an order was placed is
        # the version that governs it. Publishing this early was the notice.
        #
        # v4 covers §185 — a Restaurant may now bear the fee, in which case the
        # diner is neither charged nor shown it, and a pre-acceptance
        # cancellation is refunded IN FULL because no fee of theirs exists to
        # retain. It also renames it the platform fee (§186).
        #
        # ⚠️ **NO NOTICE PERIOD, AND THE REASON IS IN THE DOCUMENT.** §15's
        # notice exists to protect a diner from a change that costs them
        # something; every change in v4 either costs them nothing or hands them
        # money back. Delaying it would only mean charging people a fee their
        # Restaurant had already agreed to absorb. No `*_FROM` constant
        # accompanies it for the same reason: there is no instant before which
        # the old, worse-for-the-diner rule has to keep applying. An order
        # placed under v3 at a fee-bearing kitchen is refunded in full too,
        # which is more than v3 promised — and over-refunding against your own
        # published terms is not a breach of them.
        #
        # v5 covers §187 — the platform fee on an order the diner COLLECTS is ₹5
        # rather than ₹7.50, because a collection never reaches a courier. It
        # also writes collection into the document at all: v4 described an
        # ordering flow in which an address is always given, which stopped being
        # true at §169 and became impossible to leave alone once the fee itself
        # depended on the answer.
        #
        # ⚠️ **NO NOTICE PERIOD EITHER, FOR V4'S REASON EXACTLY.** The only
        # change is a charge going DOWN. §15's notice protects a diner from a
        # change that costs them something; delaying this one would mean
        # collecting ₹2.50 more per collection from people for no reason, and no
        # `*_FROM` constant accompanies it because there is no instant before
        # which the higher fee has to keep applying. An order placed under v4 and
        # cancelled tomorrow retains the fee IT was charged, which the refund
        # arithmetic reads off the order row rather than from any constant.
        #
        # ⚠️ **AND v5 REPLACES v4 ON THE DAY v4 WAS PUBLISHED.** Both are dated
        # 3 October 2026. §186 is the reason: the code shipped ahead of the
        # contract once and nothing failed, so a fee change now moves the
        # document with it even when the document is a few hours old.
        #
        # v6 covers §190 — ordering from a table. For a diner it is the most
        # favourable version yet published: no platform fee at all, no delivery
        # charge, and no minimum order. What it mostly ADDS rather than changes
        # is §9, because a shared basket raises questions none of the earlier
        # versions had to answer — who may remove somebody else's dish, who is
        # paying when one person taps, and what happens to a round nobody paid
        # for when the staff close the table.
        #
        # ⚠️ **NO NOTICE PERIOD, AND THIS ONE IS NOT EVEN A CHANGE TO ANYTHING
        # EXISTING.** §16's notice protects a diner from a change that costs
        # them something. Dine-in is a new way to order that nobody is currently
        # using, and every charge in it is lower than its alternatives — so
        # delaying it would withhold a cheaper option rather than protect
        # anybody from a dearer one. Delivery and collection are untouched.
        version="v6",
    ),
    Document(
        slug="customer-privacy",
        title="Customer Privacy Policy",
        audience="customer",
        directory="customer-privacy",
        # v3 names Cashfree and payment records; older versions stay intact.
        version="v3",
    ),
    Document(
        slug="customer-deletion",
        title="Customer Data Deletion Policy",
        audience="customer",
        directory="customer-deletion",
        version="v1",
    ),
    Document(
        slug="restaurant-privacy",
        title="Restaurant Privacy Policy",
        audience="restaurant",
        directory="restaurant-privacy",
        version="v2",
    ),
    Document(
        slug="restaurant-deletion",
        title="Restaurant Data Deletion Policy",
        audience="restaurant",
        directory="restaurant-deletion",
        # v2 describes the self-serve Cancel plan button and the automatic
        # deletion 30 days after a term ends (README §182). v1 said deletion was
        # only ever an email request a person carried out — true until a
        # scheduled process started doing it unattended, and a policy that
        # describes a process nobody runs any more is the wrong half of a
        # promise. Older versions stay intact.
        version="v2",
    ),
)

BY_SLUG = {doc.slug: doc for doc in DOCUMENTS}

#: Generous for a person reading a policy on a phone and following its internal
#: links; restrictive for anything hammering the filesystem.
_READS = SlidingWindow(limit=60, window=60.0)

router = APIRouter(prefix="/api/legal", tags=["legal"])


def _read(doc: Document) -> str:
    """The document body, front matter stripped.

    ⚠️ ANCHORED ON THIS MODULE'S DIRECTORY, NOT THE REPOSITORY ROOT, and
    `app/api/terms.py:_document` records what that cost: the Dockerfile copies
    `backend/` to `/app/`, so a path resolved from the checkout root resolves to
    `/` inside the image. Every test passed and the live stack returned 503.
    """
    path = Path(__file__).resolve().parent.parent / "legal" / doc.directory / f"{doc.version}.md"
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:  # pragma: no cover - a packaging error, not a runtime one
        log.exception("legal document missing at %s", path)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "That document could not be loaded. Please try again shortly.",
        ) from None

    # The front matter is metadata for us, not for the reader.
    if raw.startswith("---"):
        _, _, rest = raw.partition("---")
        _, _, raw = rest.partition("---")
    return raw.strip()


class DocumentSummary(BaseModel):
    slug: str
    title: str
    audience: str
    version: str


class DocumentOut(DocumentSummary):
    markdown: str


@router.get("", response_model=list[DocumentSummary])
async def index() -> list[DocumentSummary]:
    """Every published policy. Not rate-limited: it reads no files."""
    return [
        DocumentSummary(
            slug=doc.slug, title=doc.title, audience=doc.audience, version=doc.version
        )
        for doc in DOCUMENTS
    ]


@router.get(
    "/{slug}",
    response_model=DocumentOut,
    dependencies=[Depends(limiter(_READS, "document reads"))],
)
async def document(
    slug: Annotated[str, PathParam(max_length=40)],
) -> DocumentOut:
    """One policy, as markdown.

    A 404 for an unknown slug names what does exist. This is a public
    documentation surface, not a resource whose existence is a secret, so
    guiding somebody who mistyped costs nothing and saves a support message.
    """
    doc = BY_SLUG.get(slug)
    if doc is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            f"No such document. Available: {', '.join(sorted(BY_SLUG))}.",
        )
    return DocumentOut(
        slug=doc.slug,
        title=doc.title,
        audience=doc.audience,
        version=doc.version,
        markdown=_read(doc),
    )
