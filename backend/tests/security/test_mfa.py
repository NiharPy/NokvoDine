"""The second factor: enrolment, replay, drift, and the codes of last resort.

⚠️ THE PROPERTIES HERE ARE THE REASON MFA IS WORTH HAVING. A second factor that
accepts a code twice, or accepts a recovery code twice, or can be enrolled twice
so that revoking one phone revokes nothing, is a login ceremony rather than a
control. Each of those is asserted below against the real implementation.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta

import pyotp
import pytest
from sqlalchemy import select

from app.core import crypto, mfa
from app.identity.whatsapp import hash_code
from app.models import MFACredential, RecoveryCode, User, UserRole

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _key(monkeypatch):
    """A real Fernet key, because `enrol` refuses to run without one.

    ⚠️ THAT REFUSAL IS ITSELF A TESTED PROPERTY (below). This fixture supplies
    the key for every other test so the refusal has to be provoked deliberately
    rather than being the accidental default.
    """
    from cryptography.fernet import Fernet

    monkeypatch.setattr(
        crypto.settings, "whatsapp_credentials_key", Fernet.generate_key().decode()
    )
    # ⚠️ THE CIPHER IS `lru_cache`d, so setting the key is not enough — without
    # this the suite silently reuses whatever key the first test cached, which
    # is exactly how the "refuses without a key" test passed while asserting
    # nothing.
    crypto.reset_cache()
    yield
    crypto.reset_cache()


async def _staff(db, name="nihar", role=UserRole.superadmin) -> User:
    user = User(name=name, role=role, password_hash="x")
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return user


def _code_now(secret: str, offset: int = 0) -> str:
    return pyotp.TOTP(secret, interval=mfa.STEP_SECONDS).at(
        int(time.time()) + offset * mfa.STEP_SECONDS
    )


async def test_enrolled_user_verifies(db):
    user = await _staff(db)
    secret, _ = await mfa.enrol(db, user, confirmed=True)

    assert await mfa.verify(db, user, _code_now(secret)) is True


async def test_a_code_cannot_be_replayed(db):
    """⚠️ THE POINT OF `last_used_step`.

    A TOTP code is valid for a whole 30-second step, so anything that observes
    one in transit — a shoulder, a proxy log, a screenshot pasted into a support
    ticket — could otherwise use it again inside that window.
    """
    user = await _staff(db)
    secret, _ = await mfa.enrol(db, user, confirmed=True)
    code = _code_now(secret)

    assert await mfa.verify(db, user, code) is True
    assert await mfa.verify(db, user, code) is False


async def test_one_step_of_drift_is_forgiven_but_not_two(db):
    user = await _staff(db)
    secret, _ = await mfa.enrol(db, user, confirmed=True)

    # ⚠️ THE PREVIOUS STEP FIRST. Accepting it must not then poison the check
    # for the current one — `last_used_step` advances, it does not lock.
    assert await mfa.verify(db, user, _code_now(secret, -1)) is True
    assert await mfa.verify(db, user, _code_now(secret, +1)) is True

    # Two steps out is a clock that is wrong enough to fix, not to accommodate.
    fresh = await _staff(db, name="other")
    other_secret, _ = await mfa.enrol(db, fresh, confirmed=True)
    assert await mfa.verify(db, fresh, _code_now(other_secret, -2)) is False
    assert await mfa.verify(db, fresh, _code_now(other_secret, +2)) is False


async def test_a_replayed_step_does_not_block_later_ones(db):
    """Spending step N must leave N+1 usable; a lock-out is not a replay guard."""
    user = await _staff(db)
    secret, _ = await mfa.enrol(db, user, confirmed=True)

    assert await mfa.verify(db, user, _code_now(secret)) is True
    assert await mfa.verify(db, user, _code_now(secret, +1)) is True


async def test_a_wrong_code_is_refused(db):
    user = await _staff(db)
    await mfa.enrol(db, user, confirmed=True)

    assert await mfa.verify(db, user, "000000") is False
    assert await mfa.verify(db, user, "") is False
    assert await mfa.verify(db, user, "not-a-code") is False


async def test_one_users_code_does_not_open_another_account(db):
    a = await _staff(db, name="alice")
    b = await _staff(db, name="bob", role=UserRole.ultraadmin)
    secret_a, _ = await mfa.enrol(db, a, confirmed=True)
    await mfa.enrol(db, b, confirmed=True)

    assert await mfa.verify(db, b, _code_now(secret_a)) is False


async def test_a_recovery_code_works_exactly_once(db):
    """⚠️ A CODE THAT SURVIVES ITS OWN USE IS A PERMANENT MFA BYPASS."""
    user = await _staff(db)
    _, codes = await mfa.enrol(db, user, confirmed=True)

    assert await mfa.verify(db, user, codes[0]) is True
    assert await mfa.verify(db, user, codes[0]) is False
    # The others are untouched by one being spent.
    assert await mfa.verify(db, user, codes[1]) is True


async def test_recovery_codes_are_not_stored_in_the_clear(db):
    """A database read must not yield a set of live bypasses."""
    user = await _staff(db)
    _, codes = await mfa.enrol(db, user, confirmed=True)

    stored = (
        (await db.execute(select(RecoveryCode).where(RecoveryCode.user_id == user.id)))
        .scalars()
        .all()
    )
    hashes = {row.code_hash for row in stored}
    for code in codes:
        assert code not in hashes
        assert code.replace("-", "") not in hashes


async def test_the_secret_is_encrypted_at_rest(db):
    """⚠️ A TOTP SECRET IS A SHARED KEY, NOT A HASH.

    Anyone holding it mints valid codes forever, without leaving a trace. So it
    cannot sit in the clear beside the account it protects.
    """
    user = await _staff(db)
    secret, _ = await mfa.enrol(db, user, confirmed=True)

    credential = await db.scalar(
        select(MFACredential).where(MFACredential.user_id == user.id)
    )
    assert secret not in credential.secret_encrypted
    assert crypto.decrypt(credential.secret_encrypted) == secret


async def test_re_enrolling_replaces_rather_than_accumulates(db):
    """⚠️ TWO LIVE SECRETS WOULD MEAN REVOKING A LOST PHONE REVOKED NOTHING."""
    user = await _staff(db)
    first, first_codes = await mfa.enrol(db, user, confirmed=True)
    second, _ = await mfa.enrol(db, user, confirmed=True)

    credentials = (
        (await db.execute(select(MFACredential).where(MFACredential.user_id == user.id)))
        .scalars()
        .all()
    )
    assert len(credentials) == 1

    assert await mfa.verify(db, user, _code_now(second)) is True
    # The old phone is dead, and so are the recovery codes it came with.
    other = await _staff(db, name="control")
    await mfa.enrol(db, other, confirmed=True)
    assert await mfa.verify(db, other, _code_now(first)) is False

    live = (
        (
            await db.execute(
                select(RecoveryCode).where(
                    RecoveryCode.user_id == user.id,
                    RecoveryCode.code_hash.in_(
                        [hash_code(mfa._normalise(c)) for c in first_codes]
                    ),
                )
            )
        )
        .scalars()
        .all()
    )
    assert live == []


async def test_a_user_with_no_credential_verifies_nothing(db):
    """The enforcement's whole basis: no credential means no way in."""
    user = await _staff(db)

    assert await mfa.is_enrolled(db, user) is False
    assert await mfa.verify(db, user, "123456") is False


async def test_enrolment_is_incomplete_until_a_code_is_proven(db):
    """⚠️ A MISTYPED QR SCAN OTHERWISE LOOKS PERFECTLY HEALTHY.

    The row exists, the secret is stored — and the account is locked out of
    itself. `confirmed_at` is what separates "we wrote a row" from "they hold a
    working authenticator".
    """
    user = await _staff(db)
    secret, _ = await mfa.enrol(db, user)  # the web path: not confirmed

    assert await mfa.is_enrolled(db, user) is False
    assert await mfa.verify(db, user, _code_now(secret)) is True
    assert await mfa.is_enrolled(db, user) is True


async def test_enrolment_refuses_without_an_encryption_key(db, monkeypatch):
    """Storing a TOTP secret in the clear is worse than having no MFA at all —
    it is the appearance of one."""
    monkeypatch.setattr(crypto.settings, "whatsapp_credentials_key", "")
    crypto.reset_cache()
    user = await _staff(db)

    with pytest.raises(RuntimeError, match="whatsapp_credentials_key"):
        await mfa.enrol(db, user, confirmed=True)


async def test_owners_are_not_in_scope(db):
    """Requiring an authenticator app of every restaurant owner in India would
    cost more sign-ins than it protects."""
    owner = await _staff(db, name="kitchen", role=UserRole.owner)

    assert mfa.requires_mfa(owner) is False
    assert mfa.requires_mfa(await _staff(db, name="s", role=UserRole.superadmin))
    assert mfa.requires_mfa(await _staff(db, name="u", role=UserRole.ultraadmin))


async def test_recovery_codes_avoid_ambiguous_characters(db):
    """They get read aloud down a phone line and typed by someone locked out."""
    user = await _staff(db)
    _, codes = await mfa.enrol(db, user, confirmed=True)

    assert len(codes) == mfa.RECOVERY_CODES
    assert len(set(codes)) == mfa.RECOVERY_CODES
    for code in codes:
        assert not set(code) & set("IO01")


async def test_a_recovery_code_is_accepted_however_it_is_typed(db):
    """Spacing and case are how a human copies from paper, not a wrong code."""
    user = await _staff(db)
    _, codes = await mfa.enrol(db, user, confirmed=True)

    assert await mfa.verify(db, user, codes[0].lower().replace("-", " ")) is True
