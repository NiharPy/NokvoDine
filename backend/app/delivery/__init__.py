"""Getting the food to the door.

The third provider seam in this codebase, after `app/channels/` (who carries the
messages) and `app/catalog/` (who holds the menu). It differs from both in one
way that shapes everything: those answer "which provider serves this tenant" and
this one answers "which of several should carry THIS order" — so the registry
returns a list and there is a router above it.

    base.py         what a courier is; no database, no scoring
    registry.py     which couriers a restaurant can use right now
    reliability.py  how often one actually delivers  (pure)
    router.py       expected cost in paise, and the winner  (pure)
    fake.py         a courier for tests and local development
"""
