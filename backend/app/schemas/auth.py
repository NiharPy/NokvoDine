"""Request and response models for auth.

Validation lives here rather than in the route so the rules are visible in the
generated OpenAPI schema and the frontend can mirror them.
"""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

NAME_PATTERN = r"^[A-Za-z0-9._-]+$"


class SignupRequest(BaseModel):
    name: str = Field(min_length=3, max_length=32, pattern=NAME_PATTERN)
    password: str = Field(min_length=8, max_length=128)


class LoginRequest(BaseModel):
    name: str = Field(min_length=1, max_length=32)
    password: str = Field(min_length=1, max_length=128)


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    restaurant_id: int | None
    created_at: datetime
