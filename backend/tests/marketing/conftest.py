"""Database fixtures for the marketing suite.

⚠️ IMPORTED FROM `tests/cart/conftest.py`, NOT COPIED. That file builds an
in-memory schema from an explicit table list and documents, table by table, why
each one is a genuine dependency rather than a convenience. A second copy would
drift from it the first time a table is added there — and the copy is the one
nobody would think to update.

Marketing needs exactly what the ordering path needs: a restaurant, a second
restaurant to prove tenant scoping, and the diner-keyed tables the inbound
handler writes to.
"""

from tests.cart.conftest import (  # noqa: F401
    db,
    other_restaurant,
    restaurant,
    sessions,
)
