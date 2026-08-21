"""The WhatsApp provider seam.

NOKVO Dine reaches WhatsApp through a BSP (Gupshup) today and will reach it
directly once Meta App Review clears. This package is the boundary between
those two facts and the rest of the application, so that crossing it is a
per-tenant column change rather than a rewrite.

The seam is deliberately THIN, and that is a finding rather than a preference.
Gupshup's partner passthrough API speaks Meta's native format in both
directions — sends take Cloud API payloads verbatim, and a v3 callback
subscription delivers inbound events in Meta's own envelope shape. So the only
things that differ between providers are the URL, the auth header, and the body
encoding:

                 Meta Cloud API                  Gupshup passthrough
    URL          graph.facebook.com/{v}/         {partner}/partner/app/
                   {phone_number_id}/messages      {appId}/v3/message
    Auth         Authorization: Bearer {token}   Authorization: {app_token}
    Encoding     JSON                            application/x-www-form-urlencoded

Everything else — every message payload, every length limit, the whole inbound
envelope walk — is shared. `payloads.py` is therefore provider-neutral by
construction, not by translation: there is no internal message format that gets
converted at the edge, because inventing one would add a layer that has to be
kept in sync with Meta for no benefit.
"""
