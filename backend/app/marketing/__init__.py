"""Campaigns: consented audiences, prepaid, sent as approved templates.

Split the way the problem is:

    consent.py    who may be messaged at all, and how that is revoked
    audience.py   which of them a restaurant wants this time
    pricing.py    what that costs, and the floor it may never go under

⚠️ CONSENT IS NOT A FILTER APPLIED AFTERWARDS. `app/models/taste.py` states the
rule for the taste graph — *"that is what lets the read path enforce consent as
a WHERE clause instead of as a rule someone has to remember"* — and it is the
same rule here. Every audience query joins the consent table; there is no code
path that assembles recipients and then removes the unconsented ones, because
the day somebody adds a second path is the day one of them forgets.
"""
