"""Auth request/response schemas."""

from datetime import datetime
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field


class SignupRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=200)
    display_name: Optional[str] = Field(default=None, max_length=120)
    # Cloudflare Turnstile token; checked in app.core.turnstile.
    turnstile_token: Optional[str] = Field(default=None, max_length=4096)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=200)
    turnstile_token: Optional[str] = Field(default=None, max_length=4096)


class RegisterRequest(BaseModel):
    """Create-account in Firebase mode: a name and an email, never a password."""

    email: EmailStr
    display_name: Optional[str] = Field(default=None, max_length=120)
    turnstile_token: Optional[str] = Field(default=None, max_length=4096)


class ForgotRequest(BaseModel):
    email: EmailStr
    turnstile_token: Optional[str] = Field(default=None, max_length=4096)


class UserResponse(BaseModel):
    id: UUID
    email: str
    display_name: Optional[str] = None
    created_at: datetime
