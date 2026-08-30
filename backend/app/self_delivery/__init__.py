"""The restaurant's own rider, end to end.

README §56 gave a restaurant the switch — `self_delivery` turns the courier
router off, so nothing is quoted, nothing is booked and no `deliveries` row is
written. This package is the other half: who the rider is, how they are told,
and what they are allowed to change.

    tokens.py   the link, and why it is a hash in the database
    runs.py     the state machine — offered, started, delivered

⚠️ NOTHING HERE WRITES `orders.status` DIRECTLY. Every move goes through
`OrderService.set_status`, which owns the transition table, the outbox event and
the diner's notification in one transaction. That is the same rule
`app/delivery/status.py` follows for courier callbacks, and it exists because
reaching around it is what once left the entire event stream empty.
"""
