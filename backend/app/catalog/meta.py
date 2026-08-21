"""Writing products straight to Meta's Commerce API.

`POST /{catalog_id}/items_batch` — the documented, first-party path. Complete
rather than stubbed (unlike `app/onboarding/meta.py`) because the endpoint is
fully specified and the Gupshup adapter proxies this exact shape, so having it
written is what makes the two comparable.

⚠️ IT IS NOT REACHABLE FROM NOKVO'S APP TODAY. It needs `catalog_management`,
which README §13 records as deliberately dropped from the App Review submission
because no catalog code existed to screencast. Using this path means amending a
review that has been PENDING since 2026-08-16, and §23 records that touching a
submission risks its queue position. That is a decision to take deliberately.

TWO THINGS THAT LOOK LIKE SUCCESS AND ARE NOT

1. **HTTP 200 with per-item errors.** A batch can return 200 while individual
   products are refused — a bad image URL, a missing required field, a title
   over 100 characters. `validation_status` carries those, and ignoring it
   marks refused products as synced.
2. **Meta reviews items asynchronously.** A product accepted by this call can
   still be rejected minutes later. Acceptance here means "queued", not "live",
   which is why `list_retailer_ids` exists as the check on our own beliefs.
"""

from __future__ import annotations

import json
import logging

import httpx

from app.catalog.provider import (
    CatalogError,
    CatalogProvider,
    Method,
    Operation,
    OperationResult,
)

log = logging.getLogger("nokvo.catalog.meta")

GRAPH_VERSION = "v23.0"

# Meta's cap is 5,000 per request and its own docs recommend staying under
# 3,000. Well under both: a 28 MB payload ceiling is easy to approach with long
# descriptions, and a smaller batch means a transport failure costs less work.
BATCH_SIZE = 1000


class MetaCatalogProvider(CatalogProvider):
    name = "meta_cloud"

    def __init__(
        self, access_token: str, *, timeout: float = 30.0, graph_version: str = GRAPH_VERSION
    ) -> None:
        self._token = access_token
        self._timeout = timeout
        self._version = graph_version

    @property
    def configured(self) -> bool:
        return bool(self._token)

    def _url(self, path: str) -> str:
        return f"https://graph.facebook.com/{self._version}/{path}"

    async def apply(
        self, catalog_id: str, operations: list[Operation]
    ) -> list[OperationResult]:
        if not self.configured:
            raise CatalogError("meta catalog provider has no access token")

        results: list[OperationResult] = []
        for start in range(0, len(operations), BATCH_SIZE):
            chunk = operations[start : start + BATCH_SIZE]
            results.extend(await self._apply_chunk(catalog_id, chunk))
        return results

    async def _apply_chunk(
        self, catalog_id: str, chunk: list[Operation]
    ) -> list[OperationResult]:
        requests = [
            {
                "method": op.method.value,
                # DELETE identifies a PRODUCT_ITEM by `id` alone; sending the
                # full payload would be accepted but is noise, and on a deleted
                # menu item we no longer have one to send.
                "data": {"id": op.retailer_id}
                if op.method is Method.delete
                else op.data,
            }
            for op in chunk
        ]

        payload = {
            "item_type": "PRODUCT_ITEM",
            # An UPDATE for a product that does not exist yet becomes a CREATE.
            # Load-bearing: our `catalog_products` table is a BELIEF about the
            # catalog, and when it is wrong it is usually wrong in this
            # direction — we think a product is there and it is not.
            "allow_upsert": True,
            "requests": json.dumps(requests),
        }

        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.post(
                    self._url(f"{catalog_id}/items_batch"),
                    headers={"Authorization": f"Bearer {self._token}"},
                    data=payload,
                )
        except httpx.HTTPError as exc:
            raise CatalogError(f"meta catalog unreachable: {exc}") from exc

        if response.status_code != 200:
            detail = response.text[:400]
            permanent = (
                400 <= response.status_code < 500 and response.status_code != 429
            )
            raise CatalogError(
                f"catalog batch failed HTTP {response.status_code}: {detail}",
                permanent=permanent,
            )

        return _read_validation(response.json(), chunk)

    async def list_retailer_ids(self, catalog_id: str) -> set[str]:
        """Every `retailer_id` Meta says the catalog contains.

        PAGED, deliberately. Taking only the first page would read as "these
        products are missing" and the syncer would helpfully re-create products
        that already exist — turning a check on our beliefs into a source of
        duplicate writes against a 100-calls-per-hour budget.
        """
        if not self.configured:
            raise CatalogError("meta catalog provider has no access token")

        found: set[str] = set()
        next_url: str | None = self._url(
            f"{catalog_id}/products?fields=retailer_id&limit=500"
        )
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                while next_url:
                    response = await client.get(
                        next_url, headers={"Authorization": f"Bearer {self._token}"}
                    )
                    if response.status_code != 200:
                        raise CatalogError(
                            "listing catalog products failed HTTP "
                            f"{response.status_code}: {response.text[:300]}",
                            permanent=400 <= response.status_code < 500
                            and response.status_code != 429,
                        )
                    body = response.json()
                    for row in body.get("data") or []:
                        rid = (row or {}).get("retailer_id")
                        if rid:
                            found.add(str(rid))
                    next_url = ((body.get("paging") or {}).get("next")) or None
        except httpx.HTTPError as exc:
            raise CatalogError(f"meta catalog unreachable: {exc}") from exc

        return found


def _read_validation(body: dict, chunk: list[Operation]) -> list[OperationResult]:
    """Turn Meta's `validation_status` into a result per operation.

    Everything in the chunk starts as ok, and only the products Meta names are
    marked failed. That direction matters: a response shape we do not recognise
    must not silently mark a whole batch as refused and trigger an endless
    retry of writes that actually landed.
    """
    errors: dict[str, str] = {}
    for entry in body.get("validation_status") or []:
        if not isinstance(entry, dict):
            continue
        messages = [
            str(e.get("message", "")) for e in entry.get("errors") or [] if isinstance(e, dict)
        ]
        if messages:
            errors[str(entry.get("retailer_id", ""))] = "; ".join(messages)[:500]

    if errors:
        log.warning("catalog batch: %d item(s) refused by Meta", len(errors))

    return [
        OperationResult(
            retailer_id=op.retailer_id,
            ok=op.retailer_id not in errors,
            error=errors.get(op.retailer_id),
        )
        for op in chunk
    ]
