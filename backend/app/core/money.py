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


def includes_phrase(service_paise: int, *, delivery: bool) -> str:
    """"tax, delivery and the ₹7.50 platform fee" — what a total covers.

    ⚠️ **THE FIGURE IS THE CALLER'S, NEVER THIS FUNCTION'S**, which is what let
    §187 give a collection its own ₹5 fee without touching a single sentence:
    every screen passes the total it is already rendering, so a takeaway screen
    reads "tax and the ₹5 platform fee" on its own. Hard-coding the amount in
    this builder — the obvious simplification, since it was a single number
    from §19 all the way to §186 — would have quoted ₹7.50 on every collection
    in the product.

    ⚠️ **ONE BUILDER FOR FIVE SENTENCES, BECAUSE THE FEE CAN NOW BE ABSENT.**
    Each Flow screen and the WhatsApp summary names what the total includes,
    and until the fee became optional they could hard-code it because it was
    always there. A restaurant that bears NOKVO's fee charges its diners
    nothing for it and must not be shown it at all — and conditionalising five
    f-strings independently is five chances to leave a dangling "including tax,
    delivery." or to quote a fee nobody is paying. So the list is built once
    and joined once.

    ⚠️ **A PLAIN INT, NOT A `CartTotals`, AND DELIBERATELY NOT A METHOD ON IT.**
    Half the Flow suite builds its totals with `types.SimpleNamespace`, so a
    method on the dataclass is unreachable from the tests that exercise exactly
    these sentences — it broke 30 of them. A pure function of two values is
    callable from a stub, a real total, or a test, and needs no fixture at all.

    `delivery` is the caller's to decide, not something derivable from here: a
    takeaway total covers no delivery (§169) and a per-km kitchen has not
    priced it yet, and only the screen knows which of those it is showing.

    `service_paise` is **the diner's charge**, never NOKVO's revenue. Zero
    means "this kitchen is paying it", which is why the clause disappears
    rather than reading ₹0.
    """
    parts = ["tax"]
    if delivery:
        parts.append("delivery")
    if service_paise:
        parts.append(f"the {rupees(service_paise)} platform fee")
    if len(parts) == 1:
        return parts[0]
    return f"{', '.join(parts[:-1])} and {parts[-1]}"
