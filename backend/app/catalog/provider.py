"""What a catalog provider has to be able to do.

Same seam discipline as `app/channels/base.py`, and for the same reason: NOKVO
writes products through Gupshup today and directly to Meta once App Review
clears, and that should be a per-tenant swap rather than a rewrite.

The mapping in `product.py` is Meta-shaped and stays that way regardless of who
carries the write. If Gupshup turns out to want a proprietary product envelope,
that translation belongs in `gupshup.py` alone — which is the whole point of
putting the boundary here.

WRITES ARE BATCHED, NOT PER ITEM. Meta allows **100 catalog batch calls per
hour per catalog** and up to 5,000 items per call. An interface with
`create_product(item)` would invite a loop that exhausts the hourly budget on a
menu of a hundred dishes; `apply(operations)` makes the batch the unit.
"""

from __future__ import annotations

import abc
import enum
from dataclasses import dataclass, field


class CatalogError(RuntimeError):
    """A catalog operation failed. `permanent` means a retry will not help."""

    def __init__(self, message: str, *, permanent: bool = False) -> None:
        super().__init__(message)
        self.permanent = permanent


class CatalogUnavailable(CatalogError):
    """This deployment cannot manage catalogs at all.

    Distinct from a failed call. Raised when no provider is configured, or when
    the configured one has no catalog surface — which is the live question for
    Gupshup (README §37). Callers turn it into "the catalog is off" rather than
    into a retry.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message, permanent=True)


class Method(str, enum.Enum):
    create = "CREATE"
    update = "UPDATE"
    delete = "DELETE"


@dataclass
class Operation:
    """One product write.

    `data` is the full Meta `PRODUCT_ITEM` payload for CREATE and UPDATE, and
    is unused for DELETE — Meta identifies a product to delete by `id` alone.
    """

    method: Method
    retailer_id: str
    data: dict = field(default_factory=dict)


@dataclass
class OperationResult:
    """What became of one operation.

    Per-item rather than per-batch because Meta reports per-item validation
    errors inside a successful HTTP 200: a batch can "succeed" while a third of
    its products are refused for a bad image or a missing field. Recording only
    the HTTP status would mark those as synced.
    """

    retailer_id: str
    ok: bool
    error: str | None = None


class CatalogProvider(abc.ABC):
    """Reading and writing one restaurant's product catalog."""

    name: str = "provider"

    @property
    @abc.abstractmethod
    def configured(self) -> bool:
        """Whether this provider can do anything at all."""

    @abc.abstractmethod
    async def apply(
        self, catalog_id: str, operations: list[Operation]
    ) -> list[OperationResult]:
        """Apply a batch of writes. One result per operation, in any order.

        Implementations must chunk to the provider's maximum themselves —
        callers hand over the whole diff and expect it to land.
        """

    @abc.abstractmethod
    async def list_retailer_ids(self, catalog_id: str) -> set[str]:
        """What the provider says is actually in the catalog.

        Used to repair drift between `catalog_products` and reality — a row we
        believe is synced but which the catalog does not contain, or a product
        left behind by a failed delete. Our table is a belief; this is the
        check on it.
        """
