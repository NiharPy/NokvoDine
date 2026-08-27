"""Getting a restaurant's existing menu into the console.

A restaurant onboarded through Embedded Signup arrives with a live WhatsApp
connection and an empty menu, and cannot take a single order until somebody
enters every dish. They already have the menu as a PDF; this package is the
path from that file to `menu_items`.

The shape mirrors `app/onboarding/`: a service layer that talks to files and
models and never to HTTP, so the same logic serves both the merchant's own
console and a NOKVO rep acting through the admin console without either router
importing the other's tenancy rules.

    pdf.py       bytes -> text, per page. No model, no database.
    extract.py   text  -> proposed dishes. Model, no database.
    importer.py  the state machine, and the only writer of real menu rows.
    slugs.py     shared with `app/api/menu.py`, so the two cannot diverge.
"""
