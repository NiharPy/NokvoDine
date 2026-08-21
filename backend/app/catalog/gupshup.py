"""Catalog management through Gupshup. NOT IMPLEMENTED — see Phase 0.

Deliberately a refusing stub rather than a guess, and the same pattern as
`app/onboarding/meta.py`: the blocked path is a named object that says why,
instead of code that looks finished and fails on first contact.

WHAT IS UNVERIFIED

The Partner Solution permissions configured on 2026-08-21 — *Message
templates*, *Phone assets*, *Send messages and make calls* — **contain nothing
about catalogs**. Gupshup's partner documentation does not state whether a
partner can manage a client's Meta catalog at all, and no live partner account
has been available to test against. Three questions, all answerable in one
session with partner credentials:

  1. Can a partner create/read/update a catalog on a client's WABA?
  2. Which endpoints, and do they take Meta's `items_batch` shape or a
     proprietary one?
  3. Does connecting a catalog to a WABA and setting commerce settings go
     through Gupshup or through Commerce Manager?

WHY THE ANSWER BARELY CHANGES THIS PACKAGE

`product.py` produces Meta's `PRODUCT_ITEM` regardless, and `sync.py` computes
the diff regardless. If Gupshup proxies `items_batch`, this class is a URL and
an auth header away from `MetaCatalogProvider`. If it wants something
proprietary, the translation lands here and nowhere else. That is what the seam
bought.

IF THE ANSWER IS "NO", the fallback is the restaurant maintaining its own
catalog in Commerce Manager while NOKVO only sends catalog messages — the
send side and the order intake both work untouched, and `sync.py` becomes a
console screen listing what to upload.
"""

from __future__ import annotations

from app.catalog.provider import (
    CatalogProvider,
    CatalogUnavailable,
    Operation,
    OperationResult,
)

_REASON = (
    "catalog management through Gupshup is not implemented: it is unknown "
    "whether the partner surface exposes it at all, and the Partner Solution "
    "permissions granted on 2026-08-21 do not mention catalogs. See README §37, "
    "Phase 0. Until this is answered, either the restaurant maintains its "
    "catalog in Commerce Manager, or the tenant is moved to the direct Meta "
    "path (which needs catalog_management on app 1380264684311808)."
)


class GupshupCatalogProvider(CatalogProvider):
    name = "gupshup"

    @property
    def configured(self) -> bool:
        return False

    async def apply(
        self, catalog_id: str, operations: list[Operation]
    ) -> list[OperationResult]:
        raise CatalogUnavailable(_REASON)

    async def list_retailer_ids(self, catalog_id: str) -> set[str]:
        raise CatalogUnavailable(_REASON)
