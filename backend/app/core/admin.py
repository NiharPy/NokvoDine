"""Staff authorisation — the other half of `tenancy.py`.

These two modules answer different questions and must never be confused:

    tenancy.RestaurantId  ->  WHICH restaurant is this request about?
    admin.SuperAdmin      ->  MAY this caller act across all of them?

Every console route asks the first. It derives the tenant from the signed-in
user's own `restaurant_id` and nothing else, which is what makes a cross-tenant
leak structurally impossible there: there is no parameter to tamper with.
`app/api/whatsapp.py` says it outright — *"A restaurant id in a request body
would let any signed-in merchant connect, poll, or retire another restaurant's
WhatsApp number."*

The admin routes take exactly that forbidden parameter. They are safe because
the authorising axis is different — staff role, not tenant membership — and
because the two families are kept apart by construction rather than by care:

  * every admin route lives under `/api/admin` on ONE router that carries
    `Depends(require_superadmin)` at the ROUTER level, so a route added later
    cannot forget it;
  * `tests/api/test_route_authz.py` walks the live app and fails the build if
    an `/api/admin` route is missing the guard, or if any route OUTSIDE it
    accepts a `restaurant_id` parameter.

A convention would decay. A test does not.

WHY 403 AND NOT 404. The house rule for cross-tenant *resources* is 404,
because a distinct 403 confirms that an id exists in another tenant. That
reasoning does not carry up to the role gate, for two reasons.

First, it discloses nothing: the caller already knows their own role, and
`/api/admin/*` is not a secret — `app/main.py` constructs `FastAPI()` without
`openapi_url=None`, so `/openapi.json` publishes every admin path to anyone who
asks. A 404 would hide a surface that the schema is already advertising.

Second, it costs real debuggability. Inside an admin route a *genuinely
missing* restaurant is a 404, and if the role gate returned 404 too, a rep
standing in a restaurant could not tell "I am not staff" from "this restaurant
does not exist". One of those is fixed by logging in as someone else and the
other by typing a different id.

So: 403 for "you are not staff", 404 for "no such restaurant". Two questions,
two answers.
"""

from typing import Annotated

from fastapi import Depends, HTTPException, status

from app.api.auth import CurrentUser
from app.models import User


async def require_superadmin(user: CurrentUser) -> User:
    """NOKVO staff only."""
    if not user.is_superadmin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "NOKVO staff only.")
    return user


SuperAdmin = Annotated[User, Depends(require_superadmin)]


async def require_ultraadmin(user: CurrentUser) -> User:
    """The narrow gate above staff.

    ⚠️ A SUPERADMIN IS REFUSED HERE, WHICH IS THE ENTIRE POINT. `require_superadmin`
    admits both roles because an ultraadmin can do everything a superadmin can;
    this one admits only the higher tier, because the routes behind it decide who
    holds the lower one. A superadmin that could mint superadmins would make the
    distinction decorative — the model's own docstring calls that "a lie the type
    system tells".

    403 for the same reason as above: the caller already knows their own role, so
    refusing plainly costs no secrecy and saves an operator guessing whether they
    typed a bad id or lack the tier.
    """
    if not user.is_ultraadmin:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "UltraAdmin only. A superadmin cannot grant or revoke staff access.",
        )
    return user


UltraAdmin = Annotated[User, Depends(require_ultraadmin)]
