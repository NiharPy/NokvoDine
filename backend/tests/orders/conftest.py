"""Order tests reuse the cart suite's SQLite fixtures.

Same reasoning as `tests/cart/conftest.py`: the offline suite has no network and
no database, and order logic cannot be tested honestly without one. Importing
rather than duplicating keeps a single definition of the test menu, so a cart
test and an order test can never disagree about what "Chicken Biryani" costs.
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
