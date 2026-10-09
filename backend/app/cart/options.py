"""Pricing a dish's chosen options. The only place add-on money is computed.

⚠️ THE COMPLIANCE BOUNDARY RUNS THROUGH THIS FILE.

`app/models/cart.py` states the rule this has to survive: `unit_price_paise` is
"always written from `menu_items.price_paise` and never from a caller, which is
why no command object in `app.cart.commands` carries a price field at all: an
invented price is unrepresentable rather than merely rejected." README §5
records deterministic pricing as a commitment in the App Review submission.

Options are the first thing that can change what a line costs, and they arrive
from a diner's phone. So what arrives is **ids**, and this module turns ids into
money by reading `menu_options.price_delta_paise`. No function here accepts an
amount. An option id that does not belong to the dish being priced is refused
rather than ignored, and an unavailable one is refused too — both would
otherwise be a way to pay a price the restaurant did not set.

WHAT `customizations` HOLDS, now that groups exist:

    {"3": "17", "4": "22+23"}
     │     │     └── multi-select: option ids joined with '+', sorted
     │     └── single-select: one option id
     └── the group id, as a string (JSON keys are strings)

It stays the input to `variant_key_for`, so two different option sets are two
cart lines and the same set in a different order is one — unchanged behaviour,
wider vocabulary.

SELECTION IS SEPARATE FROM PRICING, and both are separate from asking. A group
the diner declined leaves no key at all; `needs_customization` is what knows
whether that was allowed. The old proxy for this — "an empty `customizations`
dict means we have not asked yet" (`app/catalog/intake.py`) — stops being true
the moment a group is optional, because declining one looks identical to never
having been asked.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.cart.errors import InvalidOptions
from app.models.menu_option import MAX_GROUPS, MAX_OPTIONS, MenuOption, MenuOptionGroup

log = logging.getLogger("nokvo.cart.options")

#: Separator between option ids inside one multi-select group's value. Must not
#: appear in an integer id, and must survive `variant_key_for`'s own `;` and `=`
#: without ambiguity.
JOIN = "+"


#: The widest a single group's stored value can legally be:
#: `MAX_OPTIONS` nine-digit ids joined by `+`.
MAX_VALUE = MAX_OPTIONS * 9 + (MAX_OPTIONS - 1)

#: The most keys a legal `customizations` dict can carry — every group on the
#: dish, plus the legacy string keys that predate group ids.
MAX_KEYS = MAX_GROUPS + 4

#: A group id is an integer; 32 characters is generous and matches what the
#: proposal validator has always allowed.
MAX_KEY = 32


def bound_customizations(value: dict) -> dict:
    """Refuse a `customizations` dict too large to be a real selection.

    ONE BOUND, TWO CALLERS. `CartProposal` (what a model may emit) and
    `AddItemIn` (what a tapped button may send) both need it, and they had
    diverged: the proposal capped a value at 64 characters and the API capped
    nothing at all. 64 was correct when the only value was `"hot"` and wrong the
    moment a multi-select group's value became ten joined ids — it would have
    refused a legitimate burrito.

    Derived from `MAX_GROUPS`/`MAX_OPTIONS` rather than typed, so raising a cap
    cannot leave a validator quietly rejecting what the schema now permits.
    """
    if len(value) > MAX_KEYS:
        raise ValueError("too many customizations")
    for key, chosen in value.items():
        if len(str(key)) > MAX_KEY:
            raise ValueError(f"customization {key!r} too long")
        if len(str(chosen)) > MAX_VALUE:
            raise ValueError(f"customization {key!r} has too many options")
    return value


@dataclass(frozen=True, slots=True)
class Priced:
    """What a set of chosen options costs, and what to show for it."""

    options_paise: int = 0
    #: `[{"group", "name", "price_paise"}]`, in group then option order. The
    #: snapshot written to `cart_items.options` and copied on to the order.
    snapshot: list[dict] = field(default_factory=list)


async def groups_for(
    db: AsyncSession, menu_item_id: int
) -> list[MenuOptionGroup]:
    """This dish's groups, options eagerly loaded, in display order."""
    rows = (
        await db.execute(
            select(MenuOptionGroup)
            .where(MenuOptionGroup.menu_item_id == menu_item_id)
            .options(selectinload(MenuOptionGroup.options))
            .order_by(MenuOptionGroup.sort_order, MenuOptionGroup.id)
        )
    ).scalars().all()
    return list(rows)


def parse_selection(value: object) -> list[int]:
    """One group's stored value -> the option ids it names.

    Defensive in the same way `app/chat/flow.py:read_response` is: this arrives
    from a diner's client, so anything unparseable yields nothing rather than
    raising. A selection that cannot be read is a selection that was not made,
    and the group's own min/max check is what turns that into a refusal.
    """
    if value is None:
        return []
    out: list[int] = []
    for part in str(value).split(JOIN):
        part = part.strip()
        if not part:
            continue
        try:
            out.append(int(part))
        except ValueError:
            continue
    return out


def selection_for(option_ids: list[int]) -> str:
    """Option ids -> the canonical stored value. Sorted, so it is stable.

    Sorted for the same reason `variant_key_for` sorts its keys: "cheese then
    jalapenos" and "jalapenos then cheese" are one cart line, not two.
    """
    return JOIN.join(str(i) for i in sorted(set(option_ids)))


async def price_options(
    db: AsyncSession,
    menu_item_id: int,
    customizations: dict | None,
    *,
    require_complete: bool = True,
) -> Priced:
    """Turn chosen option ids into money. Raises `InvalidOptions` on anything else.

    Every check here exists because its absence would be a way to pay a price
    the restaurant did not set:

      * an id from another dish — or another restaurant — is refused, not
        skipped, because skipping it would silently serve a different order;
      * an unavailable option is refused, because "sold out" that still gets
        cooked is worse than a refusal;
      * a group outside its own min/max is refused, which is what makes a
        required group actually required.

    A dish with no groups and no selections prices at zero and allocates
    nothing, which is the overwhelmingly common path.

    `require_complete=False` SKIPS THE MINIMUM CHECK ONLY, and exists for one
    caller: `app/catalog/intake.py` adds a diner's catalog cart to the cart
    FIRST and asks the dish's questions afterwards, because the payload already
    carried the items. Enforcing "answered" at add time would make that flow
    impossible. Everything else is still enforced — an id from another dish, an
    unavailable option, and too many selections are refused either way.
    
    The invariant that actually matters is not "no cart line is incomplete" but
    "no ORDER is placed with a required question unanswered", and
    `OrderService.place_order` is where that is held.
    """
    chosen = {str(k): v for k, v in (customizations or {}).items()}
    groups = await groups_for(db, menu_item_id)
    by_group = {str(g.id): g for g in groups}

    # An id naming a group this dish does not have. Refused rather than dropped:
    # it means the client is working from a different menu than we are, and
    # quietly pricing the rest would produce a line neither side agreed to.
    #
    # Legacy string keys are the exception — see `LEGACY_KEYS`.
    for key in chosen:
        if key not in by_group and key not in LEGACY_KEYS:
            raise InvalidOptions("Something about those choices doesn't match the menu.")

    total = 0
    snapshot: list[dict] = []

    for group in groups:
        ids = parse_selection(chosen.get(str(group.id)))
        options = {o.id: o for o in group.options}

        picked = []
        for option_id in ids:
            option = options.get(option_id)
            if option is None:
                raise InvalidOptions(
                    f"That isn't one of the choices for {group.title}."
                )
            if not option.available:
                raise InvalidOptions(f"{option.name} is off today, sorry.")
            picked.append(option)

        if require_complete and len(picked) < group.min_select:
            raise InvalidOptions(
                f"Please choose {group.min_select} for {group.title}."
                if group.min_select > 1
                else f"Please choose an option for {group.title}."
            )
        if len(picked) > group.max_select:
            raise InvalidOptions(
                f"You can pick at most {group.max_select} for {group.title}."
            )

        for option in picked:
            total += option.price_delta_paise
            snapshot.append(
                {
                    "group": group.title,
                    "name": option.name,
                    "price_paise": option.price_delta_paise,
                }
            )

    # FLOORED AT ZERO. Deltas are signed so "small, −₹30" is expressible, and a
    # menu misconfigured into a negative line would otherwise hit
    # `ck_cart_item_price_nonneg` as an IntegrityError from deep inside a cart
    # write. Nobody is paid to eat.
    return Priced(options_paise=max(total, 0), snapshot=snapshot)


#: Keys that predate group ids and must not be read as one.
#:
#: `"spice"` is written by the reply-button picker, by `app/catalog/intake.py`,
#: and by the root `agent.py` — which is stdlib-frozen (README §5/§6) and cannot
#: be changed in step with this. It carries no price and no group, so it prices
#: at zero and passes through untouched.
LEGACY_KEYS = frozenset({"spice"})


async def unanswered_required(
    db: AsyncSession, menu_item_id: int, customizations: dict | None
) -> list[MenuOptionGroup]:
    """Every required group this selection has not answered, in display order.

    ⚠️ **ONE PREDICATE, TWO READINGS, AND THE SECOND ONE IS WHY THIS EXISTS.**
    The chat and catalog paths ask one question per turn, so
    `needs_customization` below — which is now a thin reading of this — is all
    they ever needed. A FORM asks several at once and has a fixed number of
    slots to ask them in (`order_flow_v3.MAX_GROUPS`), so it has to know HOW
    MANY are outstanding, not merely whether any are.

    Two copies of a two-term condition is how one of them ends up with one
    term, which is the reason this is a function rather than a comprehension
    repeated in `order_flow_v3`.
    """
    chosen = {str(k): v for k, v in (customizations or {}).items()}
    return [
        group
        for group in await groups_for(db, menu_item_id)
        if group.required
        and len(parse_selection(chosen.get(str(group.id)))) < group.min_select
    ]


async def needs_customization(
    db: AsyncSession, menu_item_id: int, customizations: dict | None
) -> MenuOptionGroup | None:
    """The first required group this selection has not answered, or None.

    REPLACES "IS `customizations` EMPTY?", which `app/catalog/intake.py` used as
    a proxy for "have we asked yet". That proxy breaks as soon as a group is
    optional: a diner who was asked and declined leaves the dict exactly as
    empty as one who was never asked at all, so the catalog flow would ask them
    again forever.

    Returns the group so a caller can ask about that one specifically — the
    chat and catalog paths both ask one question per turn.
    """
    outstanding = await unanswered_required(db, menu_item_id, customizations)
    return outstanding[0] if outstanding else None


def default_selection(groups: list[MenuOptionGroup]) -> dict[str, str]:
    """What "add as is" means: every group's defaults, and nothing else.

    Only ever applied to a dish whose groups are all optional — a required
    group's default is a convenience for pre-ticking the flow, never a
    substitute for asking. `needs_customization` is what enforces that.
    """
    out: dict[str, str] = {}
    for group in groups:
        picked = [o.id for o in group.options if o.is_default and o.available]
        if picked:
            out[str(group.id)] = selection_for(picked[: group.max_select])
    return out
