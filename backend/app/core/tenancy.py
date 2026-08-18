"""Tenant scoping.

Multi-tenancy here is a single database with a shared schema and row-level
`restaurant_id` (README §7). That only holds if *every* query is scoped, so
routes resolve the tenant through this module rather than reading
`current_user.restaurant_id` and filtering by hand.

A cross-tenant menu or order leak is the failure that ends a Tech Provider
relationship, so the null case raises rather than falling back to "any
restaurant".
"""

from typing import Annotated

from fastapi import Depends, HTTPException, status

from app.api.auth import CurrentUser


async def current_restaurant_id(user: CurrentUser) -> int:
    """The tenant for this request.

    409 rather than 404: the account is valid, it just isn't attached to a
    restaurant yet. Signup doesn't ask which one, so this is reachable.
    """
    if user.restaurant_id is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "This account is not linked to a restaurant yet.",
        )
    return user.restaurant_id


RestaurantId = Annotated[int, Depends(current_restaurant_id)]
