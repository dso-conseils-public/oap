from datetime import datetime, timezone

from pydantic import BaseModel, Field


class User(BaseModel):
    username: str
    email: str | None = None
    full_name: str | None = None
    disabled: bool | None = None


class SessionData(BaseModel):
    username: str
    role: str = "anonymous"
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
