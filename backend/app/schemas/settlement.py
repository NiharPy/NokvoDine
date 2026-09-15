"""The same bank validation for staff onboarding and restaurant Settings."""
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class BankDetailsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bank_account_number: str | None = Field(default=None, max_length=18)
    bank_ifsc: str | None = Field(default=None, max_length=11)
    bank_account_holder: str | None = Field(default=None, max_length=100)

    @field_validator("bank_ifsc", mode="before")
    @classmethod
    def _known_ifsc(cls, value: str | None) -> str | None:
        if value is not None and not isinstance(value, str):
            raise ValueError("An IFSC must be text.")
        if value is None or not value.strip():
            return None
        from app.kyc.bank import validate_ifsc

        try:
            return validate_ifsc(value)
        except ValueError as exc:
            raise ValueError(str(exc)) from exc

    @field_validator("bank_account_number", mode="before")
    @classmethod
    def _plausible_account(cls, value: str | None) -> str | None:
        if value is not None and not isinstance(value, str):
            raise ValueError("An account number must be text, including leading zeros.")
        if value is None or not value.strip():
            return None
        from app.kyc.bank import validate_account

        try:
            return validate_account(value)
        except ValueError as exc:
            raise ValueError(str(exc)) from exc

    @field_validator("bank_account_holder", mode="before")
    @classmethod
    def _account_holder(cls, value):
        return " ".join(value.split()) or None if isinstance(value, str) else value

    @model_validator(mode="after")
    def _bank_details_are_complete(self):
        """Send all three bank fields together; an empty body retries saved details.

        The same schema is inherited by staff create/update requests. Missing
        fields never mean clearing an existing account.
        """
        sent = [
            self.bank_account_number, self.bank_ifsc, self.bank_account_holder
        ]
        given = [f for f in sent if f]
        if given and len(given) != 3:
            raise ValueError(
                "Bank details need the account number, the IFSC and the name "
                "on the account together — a partial record cannot be paid to "
                "and cannot be verified."
            )
        return self


class SettlementOut(BaseModel):
    """Recognisable bank details, without returning the full account number."""
    model_config = ConfigDict(from_attributes=True)

    bank_ifsc: str | None
    bank_account_holder: str | None
    cashfree_vendor_id: str | None
