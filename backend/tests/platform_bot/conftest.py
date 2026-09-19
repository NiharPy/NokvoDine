"""Fixtures for the platform bot suite.

⚠️ THE DISCOVERY SUITE'S DATABASE, RE-EXPORTED RATHER THAN REBUILT. The front
door's recommender is a thin chooser over `app/discovery` — `find_places` and
`market` do the retrieval — so the tables it needs are exactly the tables that
suite already creates, and a second list of them here would be a list to keep
in step with the first. `tests/discovery/conftest.py:_TABLES` is deliberately
narrow, and that narrowness is worth inheriting: a fixture that creates tables
an endpoint cannot touch hides the day the endpoint starts touching them.
"""

from __future__ import annotations

from tests.discovery.conftest import db  # noqa: F401 - a fixture, used by name
