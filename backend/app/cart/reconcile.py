"""Reconcile the router's intent against what is actually in the cart.

The 201-case end-to-end benchmark left 17 failures, of which **15 were the
classifier mislabelling the message** and 0 were executor or extraction bugs.
The obvious response — edit the classifier prompt — is the wrong one, for a
measured reason: the classifier is non-deterministic (three identical runs over
100 dev cases changed 19% of labels, spreading accuracy 85.0–88.0%), so a prompt
edit needs a full 1,500-case re-benchmark to prove it did not regress, and its
effect on any individual case stays probabilistic.

Every one of those 15 is deterministically correctable from **cart state**,
which the classifier cannot see and the application already has loaded. So the
fix lives here, below the classifier, and nothing under `app/router/` changes.

This is not a second classifier. It has no model, no taxonomy of its own, and it
answers exactly one question: *given what is in this diner's cart, is the
operation the router implied consistent with the words they used?* Four rules,
each anchored to an observed failure cluster:

  A  add -> update      the named item is ALREADY in the cart, a quantity is
                        stated, and no add verb was used.
                        "biryani 5 kar do" with Chicken Biryani x2 in the cart
                        added 5 more instead of setting it to 5.

  B  none -> add        an explicit desire verb, no question, no negation, and
                        the words name exactly one available dish.
                        "chicken biryani chahiye" was read as item_availability.

  E  none -> update     the intent is `order_modification`, but the dish named
                        is sitting in the CART and a quantity is stated.
                        "change the gulab jamun to 1" was classified as
                        modifying a placed order and dropped as unsupported,
                        while the diner plainly meant the cart in front of them.

  C  none -> remove     an explicit removal verb and the words name exactly one
                        line in the cart. "butter naan teisey" (Telugu "take the
                        butter naan out") was read as item_availability.

  D  cancel -> remove   a cancellation that names a CART LINE is removing an
                        item, not cancelling a placed order.
                        "cancel the butter naan".

Safety. Rule B is the only one that can turn a non-mutation into a mutation, so
its three preconditions are conjunctive and deliberately strict. Even then a
wrong correction cannot produce a wrong mutation on its own: everything
downstream is unchanged, so the referent resolver still refuses on ambiguity and
the executor still validates. The worst a bad correction can do is turn an
answer into a clarifying question.
"""

from __future__ import annotations

import re

from app.cart.commands import CartOperation
from app.cart.extract import looks_like_clear
from app.cart.resolver import _match, _tokens
from app.router.taxonomy import Intent

# An explicit add. Its PRESENCE is what keeps Rule A from firing: "add another
# biryani" when biryani is already in the cart is an increment, and only a
# message with no add verb at all can be a set-to-N.
_ADD_VERB = re.compile(
    r"\b(add|adding|daal\s*do|daalo|daal|dalo|vey|veyi|veyyi|pettu|"
    r"one\s+more|another|more|bhi|aur\s+ek|extra|kuda)\b",
    re.IGNORECASE,
)

# Wanting a dish, as opposed to asking about one.
_DESIRE = re.compile(
    r"\b(chahiye|chaiye|chahiy|kavali|kaavali|kaavaali|"
    r"i\s+want|we\s+want|get\s+me|bring\s+me|i\s+will\s+have|i\s+ll\s+have|"
    r"order\s+me)\b",
    re.IGNORECASE,
)

# Asking about a dish. Blocks Rule B outright — "do you have X" must never
# become an order, however the rest of the sentence reads.
_QUESTION = re.compile(
    r"(\?|\b(hai\s*kya|kya\s*hai|hai\s*na|unda|undha|unnaya|undhi|"
    r"available|do\s+you\s+have|do\s+you\s+serve|got\s+any|is\s+there|"
    r"how\s+much|price|rate|kitna|kitne|entha|enta|dhara)\b)",
    re.IGNORECASE,
)

# Negation. "i dont want the gulab jamun" contains a desire verb and means the
# opposite, so Rule B must stand down and Rule C should look at it instead.
_NEGATION = re.compile(
    r"\b(dont|don\s*t|do\s+not|didnt|not|no|nahi|nahin|never|"
    r"cancel|remove|vaddu|vadhu|venda)\b",
    re.IGNORECASE,
)

# Taking something out of the cart.
_REMOVAL = re.compile(
    r"\b(remove|delete|drop|take\s+off|take\s+out|cancel|"
    r"hata\s*do|hatao|hata|nikal\s*do|nikalo|nikal|"
    r"teisey|teesey|thisey|theesey|theesi|thaggincu|"
    r"changed\s+my\s+mind|dont\s+want|don\s*t\s+want|nahi\s+chahiye|vaddu)\b",
    re.IGNORECASE,
)

# A number, spelled or written. Rule A needs one: "make the biryani" with no
# count is not a set-to-N, it is an underspecified update the pipeline asks about.
_HAS_QUANTITY = re.compile(
    r"(\b\d{1,2}\b|\b(one|two|three|four|five|six|seven|eight|nine|ten|"
    r"ek|do|teen|char|chaar|paanch|panch|"
    r"okati|oka|rendu|moodu|mudu|nalugu|aidu)\b|"
    r"[०-९१-९]|[౦-౯])",
    re.IGNORECASE,
)

# Words that mean "replace what is there", which make a set-to-N explicit even
# when the phrasing otherwise looks like an add.
_REPLACEMENT = re.compile(r"\b(instead|just|only|actually|rather)\b", re.IGNORECASE)


def _names_matching(reference: str, names: list[str]) -> list[str]:
    """Names the reference picks out, using the resolver's own matcher.

    Reused rather than reimplemented so reconciliation and resolution can never
    disagree about what "the naan" refers to.
    """
    if not reference or not names:
        return []
    return _match(reference, names, lambda n: n)


def may_apply(message: str, intent: Intent, operation: CartOperation | None) -> bool:
    """Cheap pre-check: could any rule possibly fire for this message?

    Pure regex, no database. Lets the common case — a question with none of these
    markers — keep its existing fast path of doing no cart work at all.
    """
    if operation is CartOperation.add:
        return True  # Rule A depends on cart contents, so it must look.
    if intent is Intent.simple_cancellation_request:
        return True  # Rule D
    if intent is Intent.order_modification:
        # Rule E. Gated on a stated quantity so the common "can I change my
        # order" — which names no dish and no number — keeps its fast path and
        # stays unsupported.
        return bool(_HAS_QUANTITY.search(message))
    if operation is None:
        return bool(_DESIRE.search(message) or _REMOVAL.search(message))  # B, C
    return False


def reconcile(
    intent: Intent,
    operation: CartOperation | None,
    message: str,
    reference: str | None,
    cart_names: list[str],
    menu_names: list[str],
) -> CartOperation | None:
    """The operation to actually attempt. Returns `operation` unchanged if no rule fires.

    `reference` is the extracted item wording from `app.cart.extract`, so this
    sees exactly the same string the resolver will.
    """
    # --- Rule A: a set-to-N misread as an add ------------------------------
    if operation is CartOperation.add:
        # Resolve against the FULL MENU first, then ask whether that dish is in
        # the cart. Matching the reference directly against cart names looks
        # equivalent and is not: the numeric rule in `_match` drops a number
        # that no candidate name contains, so "chicken 65" against a cart
        # holding only Chicken Biryani lost the "65", subsetted to "chicken",
        # and set the biryani to 65. Widening the candidate set keeps the
        # disambiguating token alive.
        menu_matches = _names_matching(reference or "", menu_names)
        already_in_cart = (
            len(menu_matches) == 1 and menu_matches[0] in cart_names
        )
        stated_quantity = bool(_HAS_QUANTITY.search(message))
        explicit_add = bool(_ADD_VERB.search(message))
        replacing = bool(_REPLACEMENT.search(message))

        if already_in_cart and stated_quantity and (replacing or not explicit_add):
            return CartOperation.update
        return operation

    # --- Rule D: cancelling one item is a removal, not an order cancellation -
    if intent is Intent.simple_cancellation_request:
        # "clear my cart" is sometimes classified as cancelling the order. It is
        # not — it empties the cart, and must still go through the confirmation
        # gate. Without this the clear path is simply unreachable whenever the
        # router picks cancellation, which showed up as a confirmed clear
        # reporting NOT_SUPPORTED.
        if looks_like_clear(message):
            return CartOperation.remove  # `propose()` turns this into CART_CLEAR
        if len(_names_matching(reference or "", cart_names)) == 1:
            return CartOperation.remove
        # "cancel my order" names nothing in the cart — leave it unsupported.
        return operation

    # --- Rule E: an "order modification" that is really a cart edit ----------
    #
    # `order_modification` covers two unrelated things: editing a PLACED order,
    # and — far more often — editing the cart in front of you, misread. The
    # discriminator is cart membership, and it is enough: if the dish they named
    # is in the cart, that is what they mean.
    #
    # Like Rule B, this can create a mutation where the router produced none, so
    # it carries the same kind of guards. A stated quantity is required, and the
    # dish must resolve to exactly one menu item that is already in the cart —
    # "change my order" alone still falls through to unsupported, which is the
    # correct answer for a real order.
    #
    # No order lookup, deliberately. This module is cart-only: giving it a
    # second source of truth would make it something closer to a classifier,
    # which is precisely what the docstring above rules out.
    if intent is Intent.order_modification and operation is None:
        menu_matches = _names_matching(reference or "", menu_names)
        already_in_cart = len(menu_matches) == 1 and menu_matches[0] in cart_names
        if already_in_cart and _HAS_QUANTITY.search(message):
            return CartOperation.update
        return operation

    if operation is not None:
        return operation

    # --- Rule C: a removal the router did not recognise as one ---------------
    if _REMOVAL.search(message):
        if len(_names_matching(reference or "", cart_names)) == 1:
            return CartOperation.remove
        return operation

    # --- Rule B: an order the router read as a question ----------------------
    # The strictest rule, because it is the only one that can create a mutation
    # where the router produced none. All three guards must hold.
    if (
        _DESIRE.search(message)
        and not _QUESTION.search(message)
        and not _NEGATION.search(message)
        and len(_names_matching(reference or "", menu_names)) == 1
    ):
        return CartOperation.add

    return operation
