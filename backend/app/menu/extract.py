"""Menu text in, proposed dishes out.

THIS MODULE PROPOSES. IT DOES NOT DECIDE. Nothing it returns is a menu row —
`importer.py` writes them to `menu_import_items`, where a human accepts or
rejects each one. README §5 puts pricing in deterministic code and nowhere
else, and this is the one place in the codebase where a number that a language
model produced comes near a price, so the boundary is drawn hard: the model
proposes text, `to_paise` converts it deterministically, and anything that
does not convert cleanly becomes NULL rather than a guess.

MODEL CALLS REUSE `Dispatcher`. It already owns model selection,
capability fallback and quota handling against the Azure deployments in
`app/router/routing.json` — the parts that took measurement to get right. A
second client here would be a second set of those decisions, drifting.

Runs on the `nano` tier. Reading a menu is a structured-extraction task, not a
reasoning one, and this is per-page work on a rep's clock.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass

from app.chat.dispatcher import Dispatcher
from app.router.schemas import RoutingDecision
from app.router.taxonomy import Complexity, Intent

log = logging.getLogger("nokvo.menu.extract")

#: A dish costing more than this, or less than this, is a parse that went
#: wrong — a phone number, a year, a calorie count, a table number.
#: Deliberately wide: ₹5 chai and ₹15,000 party trays are both real.
MIN_PRICE_PAISE = 500
MAX_PRICE_PAISE = 5_000_000

#: Per page. A page proposing more than this is a parse that has run away.
MAX_ITEMS_PER_PAGE = 60

_PRICE_NOISE = re.compile(r"(?i)\b(?:rs\.?|inr|mrp|rupees?)\b|[₹]")
#: Punctuation a menu wraps a price in, on either side: `Rs. 320`, `320/-`,
#: `- 320 -`. Stripped from BOTH ends — a leading stub is what "Rs." leaves
#: behind once the currency word is removed, and treating it as leftover would
#: reject a perfectly ordinary price.
_EDGE_PUNCT = re.compile(r"^[\s/\-–—,.:]+|[\s/\-–—,.:]+$")


def to_paise(raw: str | int | float | None) -> int | None:
    """A price as written on a menu, converted, or None.

    NONE IS A REAL ANSWER AND THE IMPORTANT ONE. A null price forces the
    reviewer to look at the row; a plausible wrong number does not, and that
    number would reach a diner as a real order at a real price. Everything
    ambiguous therefore resolves to None rather than to a best effort.

    Handles what Indian menus actually print: `₹320`, `Rs. 320`, `320/-`,
    `320.00`, `1,250`, `MRP 320`. Refuses ranges (`120-180` — two dishes or a
    portion choice, and picking either is inventing a price), anything with
    more than one number in it, and anything outside a sane band.

    Not in `app/core/money.py` beside `rupees()` because that module exists for
    formatting shared by three callers. This parses untrusted text from one
    caller; it moves there when a second one appears.
    """
    if raw is None:
        return None

    if isinstance(raw, bool):  # bool is an int; a True price is nonsense.
        return None

    if isinstance(raw, int):
        paise = raw * 100
        return paise if MIN_PRICE_PAISE <= paise <= MAX_PRICE_PAISE else None

    if isinstance(raw, float):
        paise = round(raw * 100)
        return paise if MIN_PRICE_PAISE <= paise <= MAX_PRICE_PAISE else None

    text = _EDGE_PUNCT.sub("", _PRICE_NOISE.sub(" ", str(raw))).strip()
    if not text:
        return None

    # A range, or a line that swept up two dishes. Either way the correct
    # price is unknowable from here.
    numbers = re.findall(r"\d[\d,]*(?:\.\d+)?", text)
    if len(numbers) != 1:
        return None

    cleaned = numbers[0].replace(",", "")
    try:
        amount = float(cleaned)
    except ValueError:
        return None

    # Reject text that carried something other than the number and the noise
    # we stripped — "320 per plate" is fine, "320 kcal" is not a price.
    leftover = _EDGE_PUNCT.sub("", text.replace(numbers[0], "", 1)).lower()
    if leftover and not re.fullmatch(r"(?:only|onwards|per\s+\w+|\+)?", leftover):
        return None

    paise = round(amount * 100)
    return paise if MIN_PRICE_PAISE <= paise <= MAX_PRICE_PAISE else None


@dataclass(frozen=True, slots=True)
class ProposedDish:
    """One dish a model believes it read. Not yet anything."""

    name: str
    category_title: str
    price_paise: int | None
    description: str | None
    veg: bool
    page: int
    source_text: str | None


_SYSTEM = """You read restaurant menus and return JSON. You never invent data.

Return a JSON object: {"items": [...]}. Each item has:
  name            the dish, as printed
  category        the heading it sits under, or "Menu" if there is none
  price           the price EXACTLY as printed, as a string ("320", "Rs 320",
                  "120-180"). Never normalise it, never guess one, and use
                  null if the dish has no price beside it.
  description     the descriptive line under the dish, or null
  veg             true if marked vegetarian, false if marked non-vegetarian,
                  null if the menu does not say
  source          the line of the menu you read this from

Rules:
- Only dishes. Skip addresses, phone numbers, opening hours, GST notes,
  taglines and page furniture.
- One entry per dish. If a dish has half and full prices, use the smaller and
  put the other in the description.
- If the page contains no dishes, return {"items": []}.
Return only the JSON object."""


class MenuExtractor:
    """Turns page text into proposals. No database, no HTTP layer."""

    def __init__(self, dispatcher: Dispatcher | None = None) -> None:
        self._dispatcher = dispatcher or Dispatcher()

    @staticmethod
    def _decision() -> RoutingDecision:
        """A synthetic routing decision.

        The router classifies DINER messages by intent; this is neither a diner
        nor a message, so nothing it produces would be meaningful. Naming the
        tier directly is honest about that — the alternative is inventing an
        intent so a classifier can map it back to the tier we already wanted.
        """
        return RoutingDecision(
            intent=Intent.menu_lookup,
            model="nano",
            confidence=1.0,
            complexity=Complexity.normal,
        )

    async def page(self, text: str, number: int) -> list[ProposedDish]:
        """Propose the dishes on one page. Never raises for content reasons."""
        if not text.strip():
            return []

        try:
            answer, _ = await self._dispatcher.complete(
                self._decision(),
                [
                    {"role": "system", "content": _SYSTEM},
                    {"role": "user", "content": text[:12000]},
                ],
                max_tokens=4000,
                temperature=0.0,
            )
        except Exception as exc:  # noqa: BLE001 - one page must not lose the rest
            log.warning("menu extract: page %s failed: %s", number, exc)
            return []

        return self._parse(answer, number)

    @staticmethod
    def _parse(answer: str, page: int) -> list[ProposedDish]:
        """Model output to dishes, discarding anything malformed.

        Tolerant of the fence a model adds despite being told not to, and
        strict about everything after that: a row without a name is not a dish,
        and a price is converted by `to_paise` rather than trusted.
        """
        blob = answer.strip()
        if blob.startswith("```"):
            blob = re.sub(r"^```(?:json)?|```$", "", blob, flags=re.MULTILINE).strip()

        try:
            payload = json.loads(blob)
        except json.JSONDecodeError:
            log.warning("menu extract: page %s returned non-JSON", page)
            return []

        rows = payload.get("items") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            return []

        dishes: list[ProposedDish] = []
        for row in rows[:MAX_ITEMS_PER_PAGE]:
            if not isinstance(row, dict):
                continue
            name = str(row.get("name") or "").strip()[:120]
            if not name:
                continue

            veg = row.get("veg")
            dishes.append(
                ProposedDish(
                    name=name,
                    category_title=str(row.get("category") or "Menu").strip()[:80]
                    or "Menu",
                    price_paise=to_paise(row.get("price")),
                    description=(str(row.get("description")).strip() or None)
                    if row.get("description")
                    else None,
                    # Unknown defaults to vegetarian, matching the column's own
                    # default. A reviewer correcting "this is chicken" is a
                    # smaller failure than a diner served meat they avoid.
                    veg=True if veg is None else bool(veg),
                    page=page,
                    source_text=(str(row.get("source")).strip()[:500] or None)
                    if row.get("source")
                    else None,
                )
            )
        return dishes

    async def pages(self, texts: list[str]) -> list[ProposedDish]:
        """Every page, in order.

        Sequential rather than gathered: these share one model deployment and
        one quota, and forty concurrent calls turns a slow import into a 429
        for the diner traffic using the same pool.
        """
        out: list[ProposedDish] = []
        for number, text in enumerate(texts, start=1):
            out.extend(await self.page(text, number))
        return out
