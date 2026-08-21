"""Money, as a diner reads it.

Amounts are integer **paise** everywhere in state and on the wire (README §5 —
never floats). This is where they become a string, and nothing here ever feeds
back into a calculation.

It lives in `core` because three modules were already formatting rupees with
three private copies of the same four lines — the WhatsApp composer, the order
notifier, and now discovery. A formatter is not a measured constant, but the
argument against duplicating it is the same one this codebase makes about
thresholds: three copies are three places to drift, and the drift shows up on
a diner's bill rather than in a test.

Mirrors `rupees()` in `agent.py` and `formatPaise()` in
`frontend/lib/money.ts`, so WhatsApp, the console and the web surface render
the same number identically.
"""

from __future__ import annotations


def rupees(paise: int) -> str:
    """45075 -> "₹450.75", 45000 -> "₹450"."""
    whole, frac = divmod(int(paise), 100)
    return f"₹{whole:,}" if frac == 0 else f"₹{whole:,}.{frac:02d}"
