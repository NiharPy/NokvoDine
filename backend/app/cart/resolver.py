"""ReferentResolver — turns "make it one" into a specific cart line, or refuses.

This layer exists because of a measured failure. In the v5 router benchmark,
15 `simple_cart_update` messages were classified `unknown` for one reason: the
classifier's rule said `unknown` means "points at something earlier and names
nothing identifiable", and "make it one" does exactly that. The classifier had
no cart to resolve "it" against, so it reported the only thing it honestly
could.

The fix is architectural rather than another prompt rule. The classifier names
the OPERATION; this module names the OBJECT, deterministically, from application
state. Nothing here calls a model.

The resolution ladder, in strict order:

    1. an explicit item name in the message, matched against the CART
    2. an explicit item name, matched against the MENU  (for adds)
    3. a pronoun, resolved to the last-referenced or last-added item
    4. a pronoun with exactly one line in the cart — unambiguous by arithmetic

and two outcomes that are not failures but answers:

    AMBIGUOUS  — more than one candidate. Never guess; ask.
    NOT_FOUND  — no candidate at all. Never guess; ask.

The refusal cases matter more than the successes. A cart holding Chicken Biryani
and Mutton Biryani, given "make it one", has no correct answer — and picking
either is worse than asking, because the diner is told the wrong thing happened.
"""

from __future__ import annotations

import difflib
import enum
import re
import unicodedata
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cart.commands import CartOperation, CartProposal
from app.core.similarity import (
    MIN_FUZZY_LENGTH,
    SIMILAR_ENOUGH,
    fold,
    similar,
)
from app.models.cart import Cart, CartItem
from app.models.menu import MenuItem
from app.models.messaging import DinerSession


class Outcome(str, enum.Enum):
    resolved = "RESOLVED"
    ambiguous = "AMBIGUOUS_REFERENCE"
    not_found = "NOT_FOUND"
    empty_cart = "EMPTY_CART"


@dataclass(frozen=True)
class Resolution:
    """What the resolver concluded. Only `resolved` may reach the executor."""

    outcome: Outcome
    cart_item_id: int | None = None
    menu_item_id: int | None = None
    item_name: str | None = None
    # Populated on `ambiguous`, so the response layer can ask a question that
    # names the actual options instead of "which one?".
    candidates: list[str] = field(default_factory=list)
    # How it was resolved, for the benchmark's resolution-accuracy metric.
    strategy: str | None = None

    @property
    def ok(self) -> bool:
        return self.outcome is Outcome.resolved


# Words that carry no dish information. Stripped before matching so "the naan"
# and "naan" behave identically, and "remove the" alone matches nothing.
_STOPWORDS = frozenset(
    {
        "the", "a", "an", "my", "please", "pls", "bhai", "anna", "yaar", "akka",
        "one", "order", "cart", "from", "of", "in", "to", "that", "this",
        "kar", "karo", "kardo", "do", "de", "dena", "cheyyi", "cheyyandi",
        "remove", "delete", "hatao", "hata", "nikal", "teisey", "teesey",
        # NB: "daal"/"daalo" are the Hindi verb (to put). Bare "dal" is NOT
        # listed — it is a dish here (Dal Makhani), and stopwording it made
        # "remove the dal" resolve to nothing. `test_no_stopword_is_a_dish_word`
        # keeps that from coming back.
        "add", "daal", "daalo", "vey", "veyi", "make", "change",
        # Quantifiers of a thing already under discussion. "another one" and
        # "ek aur" name no dish, so they must reduce to nothing and be handled
        # as references; "ek aur biryani" still keeps "biryani" and matches.
        "another", "more", "again", "aur", "ek", "okati", "inko", "malli",
        "phir", "extra",
        # Grammatical filler. Every remaining word has to appear in the item's
        # name for it to match, so a stray pronoun is enough to reject the right
        # dish: "get me 3 chicken biryani" left "me chicken biryani", which is
        # not a subset of "Chicken Biryani". The end-to-end benchmark failed 33
        # adds on exactly this.
        #
        # This list is grammatical words ONLY. A word that names food stays a
        # content word even when we do not serve it — that is what makes
        # "mutton biryani" refuse instead of quietly becoming Chicken Biryani.
        "i", "me", "mine", "we", "us", "our", "you", "your", "some", "any",
        "also", "and", "or", "for", "with", "want", "need", "like", "would",
        "could", "can", "will", "just", "only", "get", "have", "give", "put",
        "kindly", "thoda", "zara", "bhi", "ko", "ke", "ki", "se", "mujhe",
        "hame", "naaku", "maaku", "kavali", "konchem", "cheyyi", "ivvu",
        "మీరు", "నాకు", "मुझे", "हमें",
        # "it" was missing, which is why "change it to 2" reached the name
        # matcher instead of the pronoun ladder. The rest are negation and
        # discourse particles that survived extraction.
        "it", "actually", "instead", "now", "off", "take", "dont", "don",
        "not", "no", "nahi", "hi", "ni", "nu", "kuda", "pettu", "chahiye",
    }
)


# The similarity rule now lives in `app/core/similarity.py`, because the
# discovery search needs the same judgement and a measured threshold must not
# exist in two places. The reasoning, and the test that re-derives the gap from
# `menu.json`, are unchanged — only the definition moved.
_SIMILAR_ENOUGH = SIMILAR_ENOUGH
_MIN_FUZZY_LENGTH = MIN_FUZZY_LENGTH
_similar = similar
_fold = fold


def _tokens(text: str) -> set[str]:
    return {t for t in _fold(text).split() if t and t not in _STOPWORDS}


class ReferentResolver:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    @staticmethod
    def _is_referential(proposal: CartProposal) -> bool:
        """Does this proposal name a dish, or point at one?

        Broader than `CartProposal.is_referential`, which only knows the pronoun
        list. "the", "another one" and "one more" are not pronouns but name no
        dish either, and treating them as a failed *name* match produced "I
        couldn't find that item" where the right answer was "which one?".
        """
        if proposal.is_referential:
            return True
        # Digits do not name a dish. "make it 3" leaves {"3"} once "it" is
        # dropped, which is non-empty and used to send it down the name-matching
        # path, where it matched nothing. Referentiality depends on whether any
        # WORD survives, not any token.
        return not any(
            not token.isdigit() for token in _tokens(proposal.item_reference or "")
        )

    async def resolve(
        self,
        proposal: CartProposal,
        restaurant_id: int,
        diner_wa_id: str,
        cart: Cart | None,
    ) -> Resolution:
        """Resolve a proposal's `item_reference` against cart, menu and memory."""
        if proposal.operation is CartOperation.add:
            return await self._resolve_for_add(proposal, restaurant_id, diner_wa_id)
        return await self._resolve_in_cart(proposal, restaurant_id, diner_wa_id, cart)

    # ------------------------------------------------------------------- adds
    async def _resolve_for_add(
        self, proposal: CartProposal, restaurant_id: int, diner_wa_id: str
    ) -> Resolution:
        """Adds resolve against the MENU: the item is not in the cart yet."""
        items = await self.menu_items(restaurant_id)

        if not self._is_referential(proposal):
            matches = _match(proposal.item_reference or "", items, lambda i: i.name)
            return self._from_matches(matches, proposal.item_reference, "menu_name")

        # "add another one", "wo wala daal do" — the object is remembered.
        remembered = await self._remembered(restaurant_id, diner_wa_id)
        if remembered is not None:
            item = next((i for i in items if i.id == remembered), None)
            if item is not None:
                return Resolution(
                    Outcome.resolved,
                    menu_item_id=item.id,
                    item_name=item.name,
                    strategy="session_memory",
                )
        return Resolution(Outcome.not_found, strategy="add_unresolved")

    # ------------------------------------------------------- update / remove
    async def _resolve_in_cart(
        self,
        proposal: CartProposal,
        restaurant_id: int,
        diner_wa_id: str,
        cart: Cart | None,
    ) -> Resolution:
        lines = list(cart.items) if cart is not None else []
        if not lines:
            return Resolution(Outcome.empty_cart, strategy="empty_cart")

        # ⚠️ **ON A SHARED CART THE ASKING DINER'S OWN LINES COME FIRST, AND
        # WITHOUT THIS EVERY BRANCH BELOW IS WRONG IN THE SAME DIRECTION.**
        #
        # Branch 2 says "exactly one line in the cart: 'it' cannot mean anything
        # else", which is true of one person's cart and false of a table's. Bob
        # says "remove it" while the cart holds Alice's single paneer tikka, and
        # it is removed — confidently, with `Outcome.resolved`, no ambiguity
        # raised, and nothing to tell Alice her dish is gone. Branch 3 fails the
        # same way from the other end: `remembered` is Bob's own session memory
        # and the line it matches can be Alice's.
        #
        # Narrowing first makes both branches mean what they say. A diner with
        # no lines of their own still falls through to the whole table's — at a
        # shared bill anyone may fix anyone's order, which is a decision taken
        # in §190 and not an accident of this filter.
        #
        # It also fixes branch 4 for free: the ambiguous candidate list was
        # plain dish names, so two diners who both ordered a biryani would have
        # produced "Chicken Biryani or Chicken Biryani?".
        if cart is not None and cart.table_sitting_id is not None:
            mine = [line for line in lines if line.added_by_wa_id == diner_wa_id]
            if mine:
                lines = mine

        names = await self._names_for(lines)

        # 1. An explicit name always wins over memory: if the diner said "naan",
        #    they mean the naan even if they were just talking about biryani.
        if not self._is_referential(proposal):
            matches = _match(
                proposal.item_reference or "", lines, lambda line: names[line.id]
            )
            return self._from_matches(
                matches,
                proposal.item_reference,
                "cart_name",
                names=names,
            )

        # 2. Exactly one line in the cart: "it" cannot mean anything else.
        if len(lines) == 1:
            line = lines[0]
            return Resolution(
                Outcome.resolved,
                cart_item_id=line.id,
                menu_item_id=line.menu_item_id,
                item_name=names[line.id],
                strategy="only_line_in_cart",
            )

        # 3. Several lines and a pronoun: fall back to what was last touched.
        remembered = await self._remembered(restaurant_id, diner_wa_id)
        if remembered is not None:
            candidates = [line for line in lines if line.menu_item_id == remembered]
            if len(candidates) == 1:
                line = candidates[0]
                return Resolution(
                    Outcome.resolved,
                    cart_item_id=line.id,
                    menu_item_id=line.menu_item_id,
                    item_name=names[line.id],
                    strategy="session_memory",
                )

        # 4. Genuinely ambiguous. This is the important branch.
        return Resolution(
            Outcome.ambiguous,
            candidates=[names[line.id] for line in lines],
            strategy="pronoun_multiple_lines",
        )

    # -------------------------------------------------------------- internals
    def _from_matches(
        self,
        matches: list,
        reference: str | None,
        strategy: str,
        names: dict[int, str] | None = None,
    ) -> Resolution:
        if not matches:
            return Resolution(Outcome.not_found, strategy=f"{strategy}_miss")
        if len(matches) > 1:
            labels = [
                names[m.id] if names else m.name  # type: ignore[union-attr]
                for m in matches
            ]
            return Resolution(
                Outcome.ambiguous, candidates=labels, strategy=f"{strategy}_ambiguous"
            )

        match = matches[0]
        if isinstance(match, CartItem):
            return Resolution(
                Outcome.resolved,
                cart_item_id=match.id,
                menu_item_id=match.menu_item_id,
                item_name=names[match.id] if names else None,
                strategy=strategy,
            )
        return Resolution(
            Outcome.resolved,
            menu_item_id=match.id,
            item_name=match.name,
            strategy=strategy,
        )

    async def menu_items(self, restaurant_id: int) -> list[MenuItem]:
        return list(
            (
                await self._db.execute(
                    select(MenuItem).where(
                        MenuItem.restaurant_id == restaurant_id,
                        MenuItem.available.is_(True),
                    )
                )
            )
            .scalars()
            .all()
        )

    async def cart_line_names(self, cart: Cart | None) -> list[str]:
        """Display names of the lines currently in the cart.

        Shared with `app.cart.reconcile` so reconciliation and resolution can
        never disagree about what is in the cart.
        """
        lines = list(cart.items) if cart is not None else []
        if not lines:
            return []
        names = await self._names_for(lines)
        return [names[line.id] for line in lines]

    async def _names_for(self, lines: list[CartItem]) -> dict[int, str]:
        ids = {line.menu_item_id for line in lines}
        rows = (
            (await self._db.execute(select(MenuItem).where(MenuItem.id.in_(ids))))
            .scalars()
            .all()
        )
        by_id = {item.id: item.name for item in rows}
        return {line.id: by_id.get(line.menu_item_id, "item") for line in lines}

    async def _remembered(self, restaurant_id: int, diner_wa_id: str) -> int | None:
        session = (
            await self._db.execute(
                select(DinerSession).where(
                    DinerSession.restaurant_id == restaurant_id,
                    DinerSession.diner_wa_id == diner_wa_id,
                )
            )
        ).scalar_one_or_none()
        if session is None:
            return None
        return session.last_referenced_menu_item_id or session.last_added_menu_item_id


def _match(reference: str, candidates: list, label) -> list:
    """Every candidate whose name the reference plausibly picks out.

    Three passes, most exact first, and the first pass that finds anything wins.
    Returning *all* matches at that precision level rather than the best one is
    deliberate: "biryani" against two biryanis must come back as two, so the
    caller can refuse. A scoring function that broke the tie would be the bug.
    """
    wanted = _tokens(reference)
    if not wanted:
        return []

    # A digit in the reference is usually a quantity ("add 3 biryani") but can be
    # part of the dish ("Chicken 65"). Telling them apart needs the menu, which
    # only this layer has: a number that appears in some candidate's name is part
    # of a name, and one that appears in none was a count. Dropping "65"
    # indiscriminately made "chicken 65" match both Chicken 65 and Butter
    # Chicken, so the order came back ambiguous.
    numeric = {t for t in wanted if t.isdigit()}
    if numeric:
        in_names = set()
        for candidate in candidates:
            in_names |= {t for t in _tokens(label(candidate)) if t.isdigit()}
        wanted -= numeric - in_names
        if not wanted:
            # Everything the reference had was a quantity. An empty set is a
            # subset of every name, so falling through here matched ALL
            # candidates — "reduce it to 1" reduced to {"1"}, then to {}, and
            # with one line in the cart that looked unambiguous enough to
            # delete it. No tokens means no evidence, which means no match.
            return []

    exact = [c for c in candidates if _fold(label(c)) == _fold(reference)]
    if exact:
        return exact

    # All of the reference's words appear in the name: "chicken biryani" and
    # also "biryani" -> Chicken Biryani.
    subset = [c for c in candidates if wanted <= _tokens(label(c))]
    if subset:
        return subset

    # Third pass: the same words, spelled the way a diner actually types them.
    # "chicken biriyani" is Chicken Biryani; a real WhatsApp message found this.
    #
    # Note what this is NOT: every reference token must still find a match. It is
    # the exact-equality requirement that is relaxed, never the completeness
    # requirement — so "mutton biryani" still fails, because "mutton" resembles
    # nothing on the menu (0.15 against "chicken"). That is the property that
    # stopped a diner being handed a different dish, and it survives intact.
    fuzzy = [
        c
        for c in candidates
        if all(
            any(_similar(w, t) for t in _tokens(label(c)))
            for w in wanted
        )
    ]
    if fuzzy:
        return fuzzy

    # There is deliberately NO fourth, any-word-overlap pass.
    #
    # There was one, and end-to-end testing caught what it does: "add 2 mutton
    # biryani" against a menu whose only biryani is chicken shares the word
    # "biryani", so it matched — and silently added Chicken Biryani. The diner
    # asked for a dish we do not serve and was given a different one.
    #
    # Substituting a dish is worse than refusing. Every word the diner said has
    # to appear in the item's name, and if that leaves nothing, the honest
    # answer is that we do not have it.
    return []
