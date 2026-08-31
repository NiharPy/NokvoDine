"""Customer support: a diner reporting a problem, and the restaurant answering.

    service.py   opening a ticket, answering it, and counting what is overdue

⚠️ THE OVERDUE COUNT IS A RANKING INPUT. `app/api/discovery.py` reads it on
every search, so `penalties_for` is written to be one indexed query over a
bounded candidate set rather than a per-restaurant lookup. A reputation signal
that made search slower would be removed within a week and the incentive would
go with it.
"""
