"""Typed cart commands, in two layers that must not be confused.

The safety property this module exists to enforce is structural rather than
procedural:

    PROPOSAL  — what a model may produce. Carries a *reference* ("the naan",
                "it") and never a menu_item_id, never a price.
    COMMAND   — what the executor accepts. Carries a resolved menu_item_id and
                never a reference, never a price.

Only `app.cart.resolver` can turn the first into the second. That means "the LLM
invented menu_item_id 9999" and "the LLM supplied its own price" are not
mistakes the executor has to catch — they are states that cannot be constructed,
because no proposal type has an id field and no type in this module has a price
field at all. Prices come from `menu_items.price_paise` inside the service, on
every write.

`quantity=0` is deliberately rejected rather than silently treated as removal.
"make it zero" is a real thing a diner says, and it is destructive, so it has to
travel the `CartRemove` path where the confirmation rules in
`app.cart.safety` apply. Accepting 0 here would route a destructive intent
through the non-destructive branch.
"""

from __future__ import annotations

import enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

MAX_QUANTITY = 99


class CartOperation(str, enum.Enum):
    """The mutations the router's cart intents map onto.

    Mirrors the taxonomy in `app.router.taxonomy` but is deliberately a separate
    enum: intents describe what a diner *said*, operations describe what the
    application will *do*, and the mapping between them is a policy decision
    that belongs in `app.cart.intents` rather than being implied by a shared
    name.
    """

    add = "CART_ADD"
    update = "CART_UPDATE"
    remove = "CART_REMOVE"
    clear = "CART_CLEAR"
    view = "CART_VIEW"

    @property
    def destructive(self) -> bool:
        """Operations that can lose a diner's work if resolved wrongly."""
        return self in (CartOperation.remove, CartOperation.clear)


class _Frozen(BaseModel):
    # Immutable: a command that has passed validation must not be edited on its
    # way to the executor, or validation proves nothing about what executes.
    model_config = ConfigDict(frozen=True, extra="forbid")


# --------------------------------------------------------------------- proposal
class CartProposal(_Frozen):
    """An unresolved intent to change the cart. The model's half of the contract.

    `item_reference` is whatever the diner actually said — "the naan", "chicken
    biryani", "it", "that one", or nothing at all. Resolving it is the
    application's job, never the model's.
    """

    operation: CartOperation
    item_reference: str | None = Field(default=None, max_length=200)
    quantity: int | None = Field(default=None, ge=1, le=MAX_QUANTITY)
    customizations: dict[str, str] = Field(default_factory=dict)

    #: The diner's own words for what they wanted changed — "extra cheese, no
    #: onions" — kept unresolved, exactly like `item_reference`. It means
    #: nothing until a dish is known, because an option name only exists
    #: relative to one, so turning it into option ids happens after resolution.
    #:
    #: NEVER A PRICE AND NEVER AN ID. Same contract as the rest of this module:
    #: a proposal carries words, a command carries ids, and only the layer that
    #: can see the real menu turns one into the other.
    modifier_text: str = Field(default="", max_length=200)

    @field_validator("customizations")
    @classmethod
    def _bounded(cls, value: dict[str, str]) -> dict[str, str]:
        # A model can emit an arbitrarily large object and a cart line's
        # `variant_key` is finite, so bound it here rather than truncating
        # later. The numbers live in `app/cart/options.py`, derived from the
        # group and option caps — this validator's own 64-character value limit
        # was correct when the only value was "hot" and would have refused a
        # ten-option multi-select group.
        from app.cart.options import bound_customizations

        return bound_customizations(value)

    @property
    def is_referential(self) -> bool:
        """True when the reference cannot be understood without context.

        These are the cases the v5 router benchmark showed being misread as
        `unknown` — "make it one" names an operation perfectly well and names no
        item at all.
        """
        if self.item_reference is None:
            return True
        return self.item_reference.strip().lower() in _PRONOUNS


_PRONOUNS = frozenset(
    {
        "it", "that", "this", "them", "those", "these",
        "that one", "this one", "the same", "same", "same one", "the other one",
        "other one", "the other",
        # Hindi / Telugu equivalents, romanised and in script. The router already
        # normalises language; these are the surface forms extraction yields.
        "wo", "woh", "vo", "yeh", "ye", "wahi", "wo hi", "vahi",
        "adi", "ade", "idi", "ide", "danni", "deenni",
        "वो", "वही", "यह", "ये", "उसी", "अदि",
        "అది", "ఇది", "అదే", "ఇదే", "దాన్ని",
    }
)


# --------------------------------------------------------------------- commands
class CartAdd(_Frozen):
    kind: Literal["CART_ADD"] = "CART_ADD"
    menu_item_id: int = Field(gt=0)
    quantity: int = Field(default=1, ge=1, le=MAX_QUANTITY)
    customizations: dict[str, str] = Field(default_factory=dict)
    # Carried through so the layer that can see the dish's options can
    # infer from it. Still words, still never priced.
    modifier_text: str = Field(default="", max_length=200)


class CartUpdate(_Frozen):
    kind: Literal["CART_UPDATE"] = "CART_UPDATE"
    cart_item_id: int = Field(gt=0)
    quantity: int = Field(ge=1, le=MAX_QUANTITY)


class CartRemove(_Frozen):
    kind: Literal["CART_REMOVE"] = "CART_REMOVE"
    cart_item_id: int = Field(gt=0)


class CartClear(_Frozen):
    kind: Literal["CART_CLEAR"] = "CART_CLEAR"


class CartView(_Frozen):
    kind: Literal["CART_VIEW"] = "CART_VIEW"


CartCommand = CartAdd | CartUpdate | CartRemove | CartClear | CartView

MUTATING: frozenset[str] = frozenset(
    {"CART_ADD", "CART_UPDATE", "CART_REMOVE", "CART_CLEAR"}
)


def mutates(command: CartCommand) -> bool:
    """Whether executing this command can change cart state.

    Used by the transactional-safety tests to assert that a question never
    produces a mutating command.
    """
    return command.kind in MUTATING
