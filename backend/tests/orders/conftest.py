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
    # The file-backed trio, for the tests that need two genuinely concurrent
    # sessions over one database rather than one session pretending. The
    # in-memory `db` cannot do it — `tests/orders/test_portions.py` races two
    # placements for a single portion.
    menu_in,
    restaurant_in,
)
