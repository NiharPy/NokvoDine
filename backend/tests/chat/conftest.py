"""Database fixture for the chat suite.

`POST /api/chat` takes a session now — it runs a real discovery search on the
diner's message before the model writes, so the answer can be grounded in rows
that exist. That makes the same three tables the discovery suite creates the
right ones here.

Imported rather than copied. It is exactly the same fixture over exactly the
same tables, and a second definition is a second thing to keep in step the day
discovery reads a fourth table.
"""

from __future__ import annotations

from tests.discovery.conftest import db  # noqa: F401  — re-exported as a fixture
