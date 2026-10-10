"""Tables a diner can sit at — read and write shapes.

An owner names a table; the CODE is ours and is never accepted from a request.
Letting a restaurant choose it would let two tables collide, let a code be
typed in a shape `app/dine_in/codes.py` cannot recognise, and — if somebody
picked an `ND` prefix — let the order-code scan in `app/api/webhooks.py` swallow
every scan of it. Minted, never supplied.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _tidy_label(value: str | None) -> str | None:
    """Collapse whitespace so "Table  7" and "Table 7" cannot both exist.

    `uq_table_restaurant_label` refuses a duplicate at the database, and a
    label differing only by a double space would read as a duplicate to every
    human while passing that constraint.

    A module-level function because both the create and the update shape need
    it, and two copies of a normaliser are two answers to "is this the same
    table" — the argument `app/menu/slugs.py` makes about its own generator.
    """
    if value is None:
        return None
    tidied = " ".join(value.split())
    if not tidied:
        raise ValueError("a table needs a name")
    return tidied


class TableCreate(BaseModel):
    """One table, named by the owner."""

    #: "7", "Patio 2", "Window". The staff's vocabulary — it is what the
    #: kitchen ticket prints, so it is not ours to normalise beyond trimming.
    label: str = Field(min_length=1, max_length=40)

    _tidy = field_validator("label")(_tidy_label)


class TableUpdate(BaseModel):
    """Rename a table, or take it out of service.

    Both optional: the console renames and deactivates from the same card, and
    a PATCH carrying one field must not blank the other.
    """

    label: str | None = Field(default=None, min_length=1, max_length=40)
    active: bool | None = None

    _tidy = field_validator("label")(_tidy_label)


class TableOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    label: str
    code: str
    active: bool
    created_at: datetime

    #: The `wa.me` link this table's QR encodes.
    #:
    #: ⚠️ **NULL WHEN THE RESTAURANT HAS NO WHATSAPP NUMBER, AND THE CONSOLE MUST
    #: SAY SO RATHER THAN PRINT A CODE.** `restaurants.whatsapp_phone` is
    #: nullable — "existing restaurants have none and must keep working" — and a
    #: QR built without it opens a chat with nobody. A sticker is laminated and
    #: put on furniture, so a wrong one is expensive to withdraw: better a card
    #: that explains the gap than a code that silently goes nowhere.
    #:
    #: Built on the server because the number is not otherwise on this page,
    #: and a second link builder in the frontend is a second thing to keep in
    #: step with `app/api/orders.py:_wa_link`.
    wa_link: str | None

    #: The open sitting at this table, if a group is there now (§190).
    #:
    #: ⚠️ **THE CONSOLE NEEDS THIS TO OFFER "CLOSE TABLE" AT ALL**, and it is
    #: the one piece of live state on an otherwise static page: a table row
    #: changes when an owner renames it, and this changes when diners sit down.
    open_sitting_id: int | None = None
    #: How many phones are at it. Shown rather than the ids, because "3 seated"
    #: is what a floor manager wants and a list of numbers is not.
    seated: int = 0
    #: When the group sat down, so staff can see a table nobody closed.
    opened_at: datetime | None = None


class ResentOut(BaseModel):
    """What staff are told after a Redo (§209).

    ⚠️ **COUNTS, NEVER NUMBERS.** A staff member needs to know whether the form
    went out and which rule stopped it; they do not need their diners' phone
    numbers echoed onto a console screen — `RestaurantRow` states that rule for
    the staff list and it holds here.

    ⚠️ **AND `sent: 0` IS AN ANSWER, NOT A FAILURE.** A table whose diners last
    wrote two days ago cannot be messaged at all; that is Meta's 24-hour rule and
    not a fault, and a button reporting "done" would send staff hunting for a
    message nobody attempted.
    """

    model_config = ConfigDict(from_attributes=True)

    sent: int
    #: Phones outside the 24-hour customer service window. Never attempted.
    outside_window: int
    #: Conversations the owner is running by hand right now.
    paused: int
    failed: int


class BillOut(BaseModel):
    """What staff are told when they settle a table (§205).

    ⚠️ **IT NAMES THE AMOUNT AND THE ROUNDS, NOT THE LINK.** The payment link
    goes to the diners over WhatsApp and nowhere else: a link on a console
    screen is one a staff member can tap, and a table's bill paid from behind
    the counter is a card payment nobody at the table authorised.
    """

    model_config = ConfigDict(from_attributes=True)

    sitting_id: int
    total_paise: int
    #: Round codes, oldest first — what the itemised bill was built from.
    rounds: list[str]
    #: How many phones were sent the bill. All of them; first to pay settles.
    told: int
