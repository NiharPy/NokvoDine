"""The invoicing suite reuses the cart suite's SQLite fixtures.

Same reasoning as `tests/orders/conftest.py`: a single definition of the test
menu, so a cart test and an invoice test can never disagree about what a dish
costs — which is exactly the disagreement an invoice exists to make impossible.
"""

from tests.cart.conftest import (  # noqa: F401
    DINER,
    OTHER_DINER,
    db,
    menu,
    other_menu,
    other_restaurant,
    restaurant,
    sessions,
    sqlite_file_db,
)
