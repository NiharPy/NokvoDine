"""Signup, login, logout, and the current-user probe."""

from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db import get_session
from app.core.security import (
    create_session_token,
    hash_password,
    needs_rehash,
    read_session_token,
    verify_password,
)
from app.models import Restaurant, User, normalize_name
from app.schemas.auth import LoginRequest, SignupRequest, UserOut

router = APIRouter(prefix="/api/auth", tags=["auth"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]


def _set_session_cookie(response: Response, user_id: int) -> None:
    response.set_cookie(
        key=settings.session_cookie_name,
        value=create_session_token(user_id),
        max_age=settings.session_ttl_minutes * 60,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )


async def _get_by_name(db: AsyncSession, name: str) -> User | None:
    result = await db.execute(select(User).where(User.name == normalize_name(name)))
    return result.scalar_one_or_none()


async def current_user(
    db: SessionDep,
    nokvo_session: Annotated[str | None, Cookie()] = None,
) -> User:
    user_id = read_session_token(nokvo_session) if nokvo_session else None
    if user_id is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not signed in")

    user = await db.get(User, user_id)
    if user is None:
        # Token is valid but the account is gone.
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not signed in")
    return user


CurrentUser = Annotated[User, Depends(current_user)]


async def _sole_restaurant_id(db: AsyncSession) -> int | None:
    """The restaurant to attach a new account to, while there is only one.

    Embedded Signup is what will eventually decide this per-merchant, and it is
    blocked on App Review (README §7). Until then a new account with no
    restaurant can't use the console at all, so attach it to the single seeded
    restaurant. Returns None the moment there is more than one — guessing
    between tenants is exactly the mistake this must never make.
    """
    ids = (await db.execute(select(Restaurant.id).limit(2))).scalars().all()
    return ids[0] if len(ids) == 1 else None


@router.post("/signup", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def signup(body: SignupRequest, response: Response, db: SessionDep) -> User:
    user = User(
        name=normalize_name(body.name),
        password_hash=hash_password(body.password),
        restaurant_id=await _sole_restaurant_id(db),
    )
    db.add(user)
    try:
        await db.commit()
    except IntegrityError:
        # Two concurrent signups can both pass a pre-check, so the unique
        # constraint is what actually decides it.
        await db.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT, "That name is already taken"
        ) from None

    await db.refresh(user)
    _set_session_cookie(response, user.id)
    return user


@router.post("/login", response_model=UserOut)
async def login(body: LoginRequest, response: Response, db: SessionDep) -> User:
    user = await _get_by_name(db, body.name)

    # Runs against a dummy hash when there's no such user, so the timing
    # doesn't reveal which names exist.
    if not verify_password(body.password, user.password_hash if user else None):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Incorrect name or password")

    assert user is not None  # verify_password can only pass with a real user

    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(body.password)
        await db.commit()

    _set_session_cookie(response, user.id)
    return user


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(response: Response) -> None:
    response.delete_cookie(
        key=settings.session_cookie_name,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )


@router.get("/me", response_model=UserOut)
async def me(user: CurrentUser) -> User:
    return user
