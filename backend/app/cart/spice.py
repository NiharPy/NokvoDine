"""Spice, as an option group like any other.

WHY THIS FILE IS SO SMALL AND SO LOAD-BEARING. Before option groups existed,
spice was the only customization the system could express, and the three levels
were written out in **four** places:

    app/schemas/menu.py:13     ("none", "mild", "medium", "hot")   ← four values
    app/chat/render.py:38      ("mild", "medium", "hot")           ← three
    app/catalog/intake.py:64   ("mild", "medium", "hot")           ← three again
    agent.py (repo root)       ("mild", "medium", "hot")           ← and again

with two different value sets and four different reply-id grammars
(`spice:SLUG:LEVEL`, `cat_spice:SLUG:LEVEL`, `spice:LEVEL:ITEM`, and the Flow's
own). Nothing derived any of them from the others.

The migration folds every `customizable: ["spice"]` dish into a real
`MenuOptionGroup`, and this module is what the migration and the readers agree
on. It is deliberately not a general "well-known groups" registry: spice earns
the special case because five things that cannot be changed together already
read `OrderItem.spice`.

⚠️ `MenuItem.spice` IS A DIFFERENT THING AND IS NOT TOUCHED. That column is the
dish's own heat — an attribute discovery filters on (`app/api/discovery.py`,
`_SPICE_ORDER`) and the taste graph maps to a preference node. What migrates is
the *question asked of the diner*, which happened to share a word.
"""

from __future__ import annotations

#: The group title the migration creates, and the string `_spice_of` matches on
#: to keep `OrderItem.spice` populated. Compared case-insensitively, because a
#: restaurant may rename it and the five legacy readers should keep working for
#: as long as the words still mean spice.
SPICE_GROUP_TITLE = "Spice level"

#: The levels offered, in order. THREE, not four: "none" is a property a dish
#: can have (`MenuItem.spice`), not a thing a diner asks for — which is the
#: divergence between `schemas/menu.py` and the three pickers, resolved in
#: favour of what was actually shown on a phone.
SPICE_LEVELS: tuple[str, ...] = ("mild", "medium", "hot")

#: Pre-ticked when the flow opens. The middle of an ordered scale is the least
#: surprising default, and it is what the old picker's centre button was.
SPICE_DEFAULT = "medium"

#: The legacy key. A cart line customized by the reply-button picker, by the
#: catalog intake, or by the stdlib demo agent carries `{"spice": "hot"}` rather
#: than a group id. `app/cart/options.py:LEGACY_KEYS` lets it through unpriced —
#: it never cost anything — and `_spice_of` reads it first.
LEGACY_KEY = "spice"
