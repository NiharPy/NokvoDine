"""Reuses the cart suite's SQLite fixtures — one definition of the schema."""

from tests.cart.conftest import (  # noqa: F401
    db,
    menu,
    restaurant,
    sessions,
    sqlite_file_db,
)
