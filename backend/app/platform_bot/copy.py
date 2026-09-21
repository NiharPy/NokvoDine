"""Every word the platform bot says.

In one file because it is the whole product surface for this number, and a
sentence a diner reads should not have to be found inside a control flow to be
changed.

⚠️ Meta's LIMITS ARE HARD AND SILENT. `whatsapp_api.py` records that the
interactive types truncate past them with no error and nothing on the diner's
phone to say so, so the ones that bite here are stated beside the strings:

    button title      20 characters
    header            60 characters
    interactive body  1024 characters

The button titles below are well inside 20 and must stay there — a truncated
button is a button that reads as a typo.
"""

#: 60 max. Says whose number this is, which is the one thing a stranger
#: receiving a WhatsApp message from an unknown +1 number wants to know first.
HEADER = "NOKVO Dine"

GREETING = (
    "Hey 👋 I'm NOKVO Dine.\n\n"
    "Tell me what you're in the mood for — *biryani*, *dosa*, *something "
    "spicy* — and I'll find the kitchens near you that actually do it well.\n\n"
    "What are you hungry for?"
)

#: 20 max, both of them.
DISCOVER_BUTTON = "Find a place"
ORDERS_BUTTON = "My orders"


def discover_body(url: str) -> str:
    """The reply to "Find a place"."""
    return (
        "Here's what's cooking near you 👇\n\n"
        f"{url}\n\n"
        "Tap whichever one tempts you and I'll drop you into their WhatsApp "
        "with the message already typed — you just hit send."
    )


def orders_body(url: str) -> str:
    """The reply to "My orders".

    ⚠️ THE EXPIRY IS SAID OUT LOUD. The link opens every order this number has
    ever placed, so a diner deserves to know it is not a bookmark — and being
    told beforehand is the difference between "it expired, tap the button
    again" and "the link is broken".
    """
    return (
        "Everything you've ordered, newest first — each one with an invoice "
        f"you can download:\n\n{url}\n\n"
        "_That link is just for you, and it stops working in an hour. Tap "
        f"*{ORDERS_BUTTON}* any time for a fresh one._"
    )


#: What the history page says when a token has run out. Kept here beside the
#: sentence that promised the hour, so the two cannot drift apart.
EXPIRED_PAGE = (
    "This link has expired. Message NOKVO Dine on WhatsApp and tap "
    f"“{ORDERS_BUTTON}” for a fresh one."
)


# ------------------------------------------------------- finding somewhere

#: 20 max. Replaces nothing — it sits beside the two that were already here,
#: spending the third and last button slot the greeting had left.
NEARBY_BUTTON = "Near me"

ASK_LOCATION = (
    "Share your location and I'll tell you what's good around you — what "
    "they cook, how far they are, and who's actually open right now."
)


def ask_location_for(terms: str) -> str:
    """The same request, when we already know what they're hungry for.

    ⚠️ THE CRAVING IS ECHOED BACK BECAUSE IT IS ABOUT TO BE FORGOTTEN.
    `recommend.py` explains why: the pin arrives in a message of its own and
    this bot stores nothing between the two. Saying "looking for biryani" is
    the only record that survives, and it is the diner's — if the pin comes
    back and the craving did not, they can see what was lost and say it again.
    """
    if not terms:
        return ASK_LOCATION
    return (
        f"*{terms}* — good shout. Share your location and I'll find who does "
        "it best near you."
    )


def picks_body(terms: str, radius_km: float, lines: list[str]) -> str:
    """The kitchens themselves.

    ⚠️ THE RADIUS IS STATED, NOT IMPLIED. `app/discovery/market.py` refuses to
    call anything outside it a recommendation; a diner told "near you" cannot
    check that claim, and one told "within 5 km" can.
    """
    opening = (
        f"Best *{terms}* within {radius_km:g} km of you:" if terms
        else f"Here's what's good within {radius_km:g} km of you:"
    )
    tail = (
        "\n\nTap any of them to open their WhatsApp — your message is already "
        "written, you just hit send."
    )
    return opening + "\n\n" + "\n\n".join(lines) + tail


def nothing_nearby(radius_km: float) -> str:
    """When the radius came back empty.

    ⚠️ IT SAYS WHY, AND IT DOES NOT WIDEN THE RADIUS TO SAVE FACE. A kitchen
    20 km away dressed up as a local pick is the exact thing the radius rule
    exists to stop, and "nothing yet" is a sentence a diner can act on — by
    waiting, or by ordering from somewhere they already know.
    """
    return (
        f"Nothing within {radius_km:g} km of you just yet — we're still "
        "signing kitchens up around you.\n\nTry a different dish, or tap "
        f"*{ORDERS_BUTTON}* to reorder something you already know you like."
    )


#: The follow-up list. Each row's id carries the diner's pin (see
#: `recommend.encode`), so tapping one asks a new question without asking for
#: their location a second time.
#:
#: ⚠️ TEN ROWS IS THE HARD CAP across all sections and these are eight, leaving
#: room for two without a payload that Meta rejects whole. The terms are fed to
#: `app/discovery/query.parse`, so each one has to be a word that parser can
#: actually read — a mood like "something light" would come back empty.
SHORTCUTS: tuple[tuple[str, str], ...] = (
    ("biryani", "Biryani"),
    ("dosa", "Dosa & idli"),
    ("pizza", "Pizza"),
    ("burger", "Burgers"),
    ("chinese", "Chinese"),
    ("thali", "Thali & meals"),
    ("dessert", "Dessert"),
    ("vegetarian", "Vegetarian"),
)

SHORTCUT_SECTION = "Popular right now"
SHORTCUT_BODY = "Fancy something else? Pick one and I'll search the same spot."
#: 20 max.
SHORTCUT_BUTTON = "Browse cravings"
