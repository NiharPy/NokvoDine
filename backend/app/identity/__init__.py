"""Who a console account belongs to, as opposed to what it may do.

`app/core/admin.py` draws the line between the two questions the system already
asked — *which restaurant is this about* and *may this caller act across all of
them*. This package answers a third, which used to have only one answer:

    identity   ->  WHO is at the keyboard?

Until now that was a name and an argon2 hash and nothing else. Facebook Login
adds a second proof of the same claim, and `facebook.py` is the whole of it.

NOTHING IN HERE GRANTS ANYTHING. A verified Facebook identity produces a
`users` row and a session cookie; it never sets `role` and never sets
`restaurant_id`. Those remain what they were before — an explicit act by
somebody who already holds authority (`python -m app.promote`, or the admin
console). An identity provider that could also grant privilege would mean
Meta's account recovery flow is NOKVO's account recovery flow.
"""
