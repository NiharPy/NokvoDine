"""Published policy documents, and the link the checkout Flow opens.

The documents live as markdown beside this module and are served by
`app/api/legal.py`. The restaurant agreement — the one thing here that is
signed rather than published — stays with `app/api/terms.py`.
"""

from __future__ import annotations

from app.core.config import settings

#: Where a diner is sent when `PUBLIC_BASE_URL` is not configured.
#:
#: ⚠️ A FALLBACK RATHER THAN A DEAD LINK. An `EmbeddedLink` whose URL is "" or a
#: bare path opens nothing while looking exactly like a working control, and the
#: control in question sits immediately above a required consent tick. A diner
#: who cannot open the policy cannot give informed consent to it.
FALLBACK_POLICY_URL = "https://nokvo.com/terms"


def policy_link() -> str:
    """The absolute URL for the policies, for the checkout Flow.

    ⚠️ `POLICY_URL` IS A PATH BY DEFAULT, AND IT IS RESOLVED HERE RATHER THAN
    STORED ABSOLUTE. A hardcoded `https://…` default is the shape that
    eventually sends a production diner to a test deployment's policy — the
    same class of mistake `public_base_url` exists to stop for webhook
    callbacks. Resolving against the configured base means each deployment
    links to its own copy, and there is one place to be wrong instead of two.

    An absolute `POLICY_URL` is still honoured, for the case where the policies
    are published somewhere that is not this deployment.
    """
    configured = (settings.policy_url or "").strip()
    if configured.startswith(("http://", "https://")):
        return configured

    base = (settings.public_base_url or "").strip().rstrip("/")
    if not base:
        return FALLBACK_POLICY_URL

    return f"{base}/{(configured or '/legal').lstrip('/')}"
