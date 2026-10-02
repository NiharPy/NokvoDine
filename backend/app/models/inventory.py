"""The portion ledger: every movement of a counter, and why it moved.

⚠️ **THE COUNTER ALONE CANNOT ANSWER THE ONLY QUESTION AN OWNER ASKS.** A
kitchen that prepped 40 biryanis and finds the dish switched off at 7pm with
nine orders on the board wants to know where the other 31 went — and
`menu_items.portions_remaining` is a single number with no memory. Without this
table the honest answer is "we don't know", which is the same complaint README
§79 records about cancellations before `cancelled_by` existed: a state nobody
can explain after the fact.

So every write to the counter appends a row here, in the same transaction as the
write it describes. The sum of `delta` over a dish is its counter — that is a
property worth being able to assert, and `tests/api/test_inventory.py` does.

⚠️ **APPEND-ONLY. NOTHING UPDATES OR DELETES A MOVEMENT.** A correction is a new
row with the opposite sign, exactly as an accounting ledger does it. Editing
history would make the sum stop reconciling with the counter, which is the one
thing this table is for.
"""

from __future__ import annotations

import enum
from datetime import UTC, datetime

from sqlalchemy import (
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class MovementReason(str, enum.Enum):
    """Why a counter moved. The vocabulary is deliberately small.

    ⚠️ NO MIGRATION IS NEEDED TO ADD A MEMBER. `Enum(native_enum=False)` emits a
    plain VARCHAR with no CHECK constraint — the same property, for the same
    reason, as `CourierProvider` in `app/models/delivery.py`, and it stops being
    true the day somebody sets `native_enum=True`.
    """

    #: The kitchen declared what it made: "I have 40 of these". Sets the
    #: counter to an absolute number rather than nudging it, so its `delta` is
    #: whatever it took to get there — including negative, when the prep is
    #: smaller than what was already on the board.
    prep = "prep"
    #: More made mid-service. Adds to the counter and deliberately leaves
    #: `portions_initial` alone.
    topup = "topup"
    #: Dropped, burnt, binned. A real downward movement that is not a sale, and
    #: the reason a bare counter plus an order list never reconciles.
    waste = "waste"
    #: An order consumed portions. Carries `order_id`.
    sale = "sale"
    #: An order that consumed portions was cancelled before the kitchen
    #: accepted it, so the food was never made. Carries `order_id`.
    restock = "restock"
    #: The kitchen stopped counting this dish. The counter goes to NULL and the
    #: dish is unlimited again; `delta` is the balance that was discarded.
    untracked = "untracked"
    #: A miscount, fixed by hand. Distinct from `waste` because "I counted
    #: wrong" and "three hit the floor" are different facts about the kitchen.
    correction = "correction"


#: Movements a person performs from the console, as opposed to ones the ordering
#: path writes. The portions routes accept only these, so no caller can forge a
#: `sale` — which would decrement stock with no order behind it.
MANUAL_REASONS = frozenset(
    {MovementReason.topup, MovementReason.waste, MovementReason.correction}
)

#: Written into `actor` when no human was responsible. A column that was NULL
#: for every automatic row would read as "we failed to record who", which is a
#: different and more worrying statement than "nobody".
SYSTEM_ACTOR = "system"


class InventoryMovement(Base):
    __tablename__ = "inventory_movements"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    # Denormalised from the item, so a tenant's ledger never has to join
    # through `menu_items` to be scoped. Same reasoning as
    # `MenuItem.restaurant_id` itself.
    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), index=True
    )
    # ⚠️ CASCADE, UNLIKE `order_id` BELOW. A movement is a fact about one dish
    # and is meaningless once the dish is gone — there is no "which item was
    # this?" to answer, because the answer was the row that was deleted.
    menu_item_id: Mapped[int] = mapped_column(
        ForeignKey("menu_items.id", ondelete="CASCADE"), index=True
    )

    #: Signed. Negative consumes, positive restores.
    delta: Mapped[int] = mapped_column(Integer)
    #: The counter immediately after this movement, as the same statement that
    #: moved it saw it. Stored rather than derived because deriving it means
    #: summing the whole history to render one row, and because it is the only
    #: way a reader can spot a counter that drifted from its ledger.
    #:
    #: NULL for `untracked`, where there is no balance afterwards.
    balance_after: Mapped[int | None] = mapped_column(Integer)

    reason: Mapped[MovementReason] = mapped_column(
        Enum(MovementReason, name="inventory_movement_reason", native_enum=False)
    )

    # ⚠️ SET NULL, NOT CASCADE. The ledger has to outlive the order: an owner
    # reconciling a day's prep against a day's sales is doing it precisely
    # because something looks wrong, and deleting the evidence with the order
    # would leave the counter unexplainable. The same choice, for the same
    # reason, as `order_items.menu_item_id`.
    order_id: Mapped[int | None] = mapped_column(
        ForeignKey("orders.id", ondelete="SET NULL"), index=True
    )

    #: Who did it: a staff email, or `SYSTEM_ACTOR` for the ordering path.
    actor: Mapped[str] = mapped_column(String(320), default=SYSTEM_ACTOR)
    #: Free text from whoever filed a waste or a correction. The whole value of
    #: "three went on the floor" is that it is not a dropdown.
    note: Mapped[str | None] = mapped_column(Text)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), index=True
    )
