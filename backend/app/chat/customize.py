"""The questions a dish asks, as a WhatsApp Flow.

A SIBLING OF `app/chat/flow.py`, BUILT TO THE SAME RULES. Static, no
data-exchange endpoint, everything baked into the send payload. Read that
module's docstring first; the constraints are identical and are not restated
here.

WHY A SECOND FLOW RATHER THAN A SCREEN ON THE FIRST. The order flow is
`PUBLISHED`, and `ensure_order_flow` refuses to update a published flow by
design — Meta's own words are that one "cannot be deleted or updated
afterwards". Adding a screen would mean minting a replacement order flow and
repointing `cart_flow_id`, for a screen reached at a completely different moment
(adding a dish, not checking out) with its own lifecycle and a much higher
change rate. Two flows, two ids, two independent publishes.

⚠️ TWO SLOT POOLS, BECAUSE A COMPONENT IS ONE KIND OR THE OTHER. A group is
single-select or multi-select; a `RadioButtonsGroup` cannot become a
`CheckboxGroup`. The tempting fix is one `CheckboxGroup` pool with
`min-selected-items`/`max-selected-items` bound to `${data.*}` — and binding a
cardinality to dynamic data is unproven, in a file whose only validator is
Meta's uploader. So the screen declares `MAX_GROUPS` of EACH, and group *i*
renders in `r{i}` or `c{i}` while its twin stays hidden. Twelve components, at
most six visible. The same reasoning that refused `If` in `flow.py`.

⚠️ A REQUIRED GROUP IS NOT PRE-ANSWERED FOR THE DINER. Pre-selecting the first
option would make "required" mean "you got Regular because you did not look",
which is the behaviour that was explicitly rejected when this was planned. Only
an option the RESTAURANT marked `is_default` is pre-ticked — that is their
choice, not ours. A required group left empty is refused by
`app/cart/options.py:price_options`, which names the group.

PRICES ARE IN THE OPTION LABELS AND NOWHERE ELSE. "Peri peri  +₹40" is built
here, server-side, from `menu_options.price_delta_paise`. The diner sees what it
costs; the submission carries only ids, and `price_options` re-reads the price.
No amount travels in either direction.
"""

from __future__ import annotations

from app.chat.flow import EMPTY, FLOW_VERSION
from app.core.money import rupees
from app.models.menu_option import MAX_GROUPS, MAX_OPTIONS

SCREEN = "CUSTOMIZE"
FORM = "customize_form"

#: Slot name prefixes. `r` renders a single-select group, `c` a multi-select
#: one; exactly one of each pair is ever visible.
SINGLE = "r"
MULTI = "c"


def _slot_names() -> list[str]:
    return [f"{SINGLE}{n}" for n in range(1, MAX_GROUPS + 1)] + [
        f"{MULTI}{n}" for n in range(1, MAX_GROUPS + 1)
    ]


def _group_data() -> dict:
    """The data model, six slots' worth.

    Six fields per group and two shapes of initial value, because a radio's
    initial value is a string and a checkbox's is an array — Flow JSON 7.0
    type-checks `init-values` against the component, so one field cannot serve
    both.
    """
    data: dict = {
        "heading": {"type": "string", "__example__": "Peri Peri Chicken Burrito"},
        "subheading": {
            "type": "string",
            "__example__": "₹320 · choose what goes in it",
        },
    }
    for n in range(1, MAX_GROUPS + 1):
        data[f"g{n}_single"] = {"type": "boolean", "__example__": n == 1}
        data[f"g{n}_multi"] = {"type": "boolean", "__example__": False}
        data[f"g{n}_title"] = {"type": "string", "__example__": "Sauces"}
        data[f"g{n}_options"] = {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "title": {"type": "string"},
                },
            },
            "__example__": [{"id": "1", "title": "Peri peri  +₹40"}],
        }
        # A radio's pre-selection, or `EMPTY` when there is none. Referencing an
        # id no option carries simply leaves the control unselected, which is
        # exactly what "no default" should look like.
        data[f"g{n}_init"] = {"type": "string", "__example__": EMPTY}
        # A checkbox's pre-selection. An empty ARRAY is legal where an empty
        # string is not — the 6.0 rule is about strings.
        data[f"g{n}_init_multi"] = {
            "type": "array",
            "items": {"type": "string"},
            "__example__": [],
        }
    return data


def flow_json() -> dict:
    """The Flow definition. Static — the same JSON serves every restaurant."""
    children: list[dict] = [
        {"type": "TextHeading", "text": "${data.heading}"},
        {"type": "TextBody", "text": "${data.subheading}"},
    ]

    for n in range(1, MAX_GROUPS + 1):
        children.append(
            {
                "type": "RadioButtonsGroup",
                "name": f"{SINGLE}{n}",
                "label": f"${{data.g{n}_title}}",
                # Never `required`, even for a required group. Requiredness is
                # per-dish and this JSON is per-WABA, and binding `required` to
                # dynamic data is unproven — the same bet `flow.py` refused to
                # make on `If`. `price_options` enforces it server-side and
                # names the group it is asking about.
                "required": False,
                "visible": f"${{data.g{n}_single}}",
                "data-source": f"${{data.g{n}_options}}",
            }
        )
        children.append(
            {
                "type": "CheckboxGroup",
                "name": f"{MULTI}{n}",
                "label": f"${{data.g{n}_title}}",
                "required": False,
                "visible": f"${{data.g{n}_multi}}",
                "data-source": f"${{data.g{n}_options}}",
            }
        )

    children.append(
        {
            "type": "Footer",
            "label": "Add to order",
            "on-click-action": {
                "name": "complete",
                # Both pools are submitted. Only one of each pair was rendered,
                # so the other arrives empty and `read_response` takes whichever
                # actually carries a selection.
                "payload": {name: f"${{form.{name}}}" for name in _slot_names()},
            },
        }
    )

    return {
        "version": FLOW_VERSION,
        "screens": [
            {
                "id": SCREEN,
                "title": "Customise",
                "terminal": True,
                "data": _group_data(),
                "layout": {
                    "type": "SingleColumnLayout",
                    "children": [
                        {
                            "type": "Form",
                            "name": FORM,
                            "init-values": {
                                **{
                                    f"{SINGLE}{n}": f"${{data.g{n}_init}}"
                                    for n in range(1, MAX_GROUPS + 1)
                                },
                                **{
                                    f"{MULTI}{n}": f"${{data.g{n}_init_multi}}"
                                    for n in range(1, MAX_GROUPS + 1)
                                },
                            },
                            "children": children,
                        }
                    ],
                },
            }
        ],
    }


def option_label(option) -> str:
    """What a diner reads on one choice, price included.

    THE ONLY PLACE A PRICE IS SHOWN INSIDE THE FLOW, and it is a label — the
    submission carries ids alone. Free options say nothing, because "+₹0" reads
    as a charge that did not happen.
    """
    if option.price_delta_paise > 0:
        return f"{option.name}  +{rupees(option.price_delta_paise)}"
    if option.price_delta_paise < 0:
        return f"{option.name}  −{rupees(abs(option.price_delta_paise))}"
    return option.name


def fits(groups: list) -> bool:
    """Whether this dish's questions fit the slots at all."""
    return 0 < len(groups) <= MAX_GROUPS and all(
        0 < len(g.options) <= MAX_OPTIONS for g in groups
    )


def screen_data(item, groups: list, inferred: dict | None = None) -> dict:
    """This dish's questions, in the flow's slots.

    Returns the send payload and the slot→group_id map. Without the map a
    submitted `r3` is an anonymous string, exactly as an anonymous `q3` would be
    in the cart flow.

    `inferred` pre-ticks what the diner's own words suggested
    (`app/cart/infer.py`). It is a SUGGESTION SHOWN FOR CONFIRMATION, never an
    application: a diner who typed "with extra cheese" opens the form with
    cheese already ticked and can untick it, and nothing is priced until they
    submit. It overrides the restaurant's defaults for the groups it names,
    because the diner said something more specific than a default.

    Unavailable options are DROPPED rather than shown greyed out: a diner cannot
    be told why a Flow option is disabled, and `price_options` would refuse it
    anyway — offering a choice that will be refused is worse than not offering
    it.
    """
    from app.cart.options import parse_selection

    inferred = {str(k): v for k, v in (inferred or {}).items()}
    data: dict = {
        "heading": item.name,
        "subheading": f"{rupees(item.price_paise)} · choose what goes in it",
    }
    slots: dict[str, int] = {}

    for index in range(1, MAX_GROUPS + 1):
        group = groups[index - 1] if index <= len(groups) else None

        if group is None:
            data[f"g{index}_single"] = False
            data[f"g{index}_multi"] = False
            data[f"g{index}_title"] = EMPTY
            data[f"g{index}_options"] = [{"id": EMPTY, "title": EMPTY}]
            data[f"g{index}_init"] = EMPTY
            data[f"g{index}_init_multi"] = []
            continue

        available = [o for o in group.options if o.available]
        single = group.single
        data[f"g{index}_single"] = single
        data[f"g{index}_multi"] = not single
        data[f"g{index}_title"] = _title(group)
        data[f"g{index}_options"] = [
            {"id": str(o.id), "title": option_label(o)} for o in available
        ] or [{"id": EMPTY, "title": EMPTY}]

        # What the DINER said beats what the restaurant defaulted to; a
        # default is a guess about everyone, their words are about this order.
        # Filtered against what is actually offered, so an inference naming a
        # sold-out option pre-ticks nothing rather than an id with no row.
        offered = {str(o.id) for o in available}
        guessed = [
            str(i) for i in parse_selection(inferred.get(str(group.id)))
            if str(i) in offered
        ]
        # Only what the RESTAURANT marked, when the diner said nothing. See the
        # module docstring on why a required group is not pre-answered.
        picked = guessed or [str(o.id) for o in available if o.is_default]
        data[f"g{index}_init"] = picked[0] if single and picked else EMPTY
        data[f"g{index}_init_multi"] = [] if single else picked[: group.max_select]

        slots[f"{SINGLE}{index}"] = group.id
        slots[f"{MULTI}{index}"] = group.id

    return {"data": data, "slots": slots}


def _title(group) -> str:
    """The group's question, with its cardinality made plain.

    WhatsApp gives no other affordance for "pick up to three" — a CheckboxGroup
    with no limit looks identical to one with a limit until the limit is hit.
    """
    if group.required and group.single:
        return group.title
    if group.single:
        return f"{group.title} (optional)"
    if group.max_select < MAX_OPTIONS:
        return f"{group.title} (up to {group.max_select})"
    return group.title


def read_response(response: dict, slots: dict) -> dict[str, str]:
    """A submission -> `{group_id: "id" | "id+id"}`, ready for `price_options`.

    TWO SLOTS PER GROUP, ONE OF WHICH WAS HIDDEN. Whichever carries a selection
    wins; if both somehow do, the visible-kind rule cannot be recovered from the
    payload, so they are merged and `price_options` refuses anything the group's
    own `max_select` does not allow. Nothing here decides what is permitted — it
    only reads.

    Defensive throughout, the same way `flow.py:read_response` is: this arrives
    from a diner's client and every value is a claim.
    """
    from app.cart.options import parse_selection, selection_for

    chosen: dict[str, list[int]] = {}
    for name, group_id in slots.items():
        raw = response.get(name)
        if raw is None:
            continue
        # A CheckboxGroup submits a list, a RadioButtonsGroup a bare string.
        values = raw if isinstance(raw, list) else [raw]
        for value in values:
            for option_id in parse_selection(value):
                chosen.setdefault(str(group_id), []).append(option_id)

    return {
        group_id: selection_for(ids) for group_id, ids in chosen.items() if ids
    }
