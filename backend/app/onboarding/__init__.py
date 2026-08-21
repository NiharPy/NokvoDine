"""Connecting a restaurant to WhatsApp, and moving it between providers.

`app/channels/` carries messages once a tenant is connected. This package is
about getting it connected in the first place, and about the transfer that
follows when NOKVO becomes its own Tech Provider.

The sequencing that governs everything here: restaurants onboard through
Gupshup's embedded signup into THEIR OWN Meta Business portfolio, with Gupshup
as a connected solution partner rather than the owner. That single choice is
what turns the eventual move off Gupshup into adding a second solution partner
and repointing a webhook, instead of a per-restaurant phone-number migration
with two-factor disabled and templates re-approved. See README §36.
"""
