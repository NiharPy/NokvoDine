"""Outbound WhatsApp: the loop that drains the notification queue.

The TRANSPORT used to live here too, as `whatsapp.py:WhatsAppSender` — one
process-wide token and one phone number, read from the environment. That is
single-tenant by construction, and it was removed rather than kept alongside
`app/channels/`: two WhatsApp senders in one codebase is precisely the
duplication the provider seam exists to prevent, and the one nobody is looking
at is the one that drifts. `app/channels/meta.py` is that class, widened past
`send_text` and taking its credentials per tenant.
"""
