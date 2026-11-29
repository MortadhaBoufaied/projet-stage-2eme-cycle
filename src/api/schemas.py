"""Request and response bodies."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

import re

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator
from typing import Annotated

Task = Literal["payment_risk", "forecast"]
_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")


def _email(value: str) -> str:
    value = value.strip().lower()
    if len(value) > 320 or not _EMAIL.match(value):
        raise ValueError("Enter a valid email address.")
    return value


# Plain validation (not EmailStr) so internal domains such as admin@finance.local are accepted.
Email = Annotated[str, AfterValidator(_email)]


class LoginIn(BaseModel):
    email: Email
    password: str = Field(min_length=1, max_length=256)


class SignupIn(BaseModel):
    company: str = Field(min_length=2, max_length=200)
    name: str = Field(min_length=1, max_length=200)
    email: Email
    password: str = Field(min_length=10, max_length=256)

    @field_validator("company", "name")
    @classmethod
    def strip(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be blank")
        return value


class PasswordChangeIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=10, max_length=256)


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    email: str
    role: str
    display_name: str
    company_id: str | None
    company_name: str | None = None
    last_login_at: datetime | None = None


class AuthOut(BaseModel):
    user: UserOut
    access_token: str
    token_type: str = "bearer"
    expires_at: datetime


class SchemaIn(BaseModel):
    column_meanings: dict[str, str] = Field(default_factory=dict)


class TrainIn(BaseModel):
    upload_id: str
    target: str = Field(min_length=1)
    features: list[str] = Field(min_length=1)
    algorithms: list[str] = Field(min_length=1)
    column_meanings: dict[str, str] = Field(default_factory=dict)
    date_column: str | None = None        # forecast only
    series_columns: list[str] = Field(default_factory=list)  # forecast only


class SaveRunIn(BaseModel):
    run_index: int = Field(ge=0)
    activate: bool = True


class CompanyStatusIn(BaseModel):
    status: Literal["active", "suspended"]


class HistoryRowsIn(BaseModel):
    rows: list[dict[str, Any]] = Field(min_length=1, max_length=5000)
