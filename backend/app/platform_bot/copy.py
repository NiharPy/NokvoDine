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
    "Hi! 👋 I'm NOKVO Dine — I help you find somewhere good to eat, and I "
    "keep hold of your past orders.\n\n"
    "What would you like to do?"
)

#: 20 max, both of them.
DISCOVER_BUTTON = "Find a place"
ORDERS_BUTTON = "My orders"


def discover_body(url: str) -> str:
    """The reply to "Find a place"."""
    return (
        "Here you go — kitchens near you, with what they're good at:\n\n"
        f"{url}\n\n"
        "Tap a place you like and you'll land in their WhatsApp with the "
        "message ready. You send it yourself."
    )


def orders_body(url: str) -> str:
    """The reply to "My orders".

    ⚠️ THE EXPIRY IS SAID OUT LOUD. The link opens every order this number has
    ever placed, so a diner deserves to know it is not a bookmark — and being
    told beforehand is the difference between "it expired, tap the button
    again" and "the link is broken".
    """
    return (
        "Your orders, newest first — with a tax invoice you can download for "
        f"each one:\n\n{url}\n\n"
        "_This link is just for you and stops working in an hour. Tap "
        f"*{ORDERS_BUTTON}* again whenever you need a fresh one._"
    )


#: What the history page says when a token has run out. Kept here beside the
#: sentence that promised the hour, so the two cannot drift apart.
EXPIRED_PAGE = (
    "This link has expired. Message NOKVO Dine on WhatsApp and tap "
    f"“{ORDERS_BUTTON}” for a fresh one."
)
