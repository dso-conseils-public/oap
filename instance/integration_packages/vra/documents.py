import re
from datetime import datetime, timezone
from typing import Annotated

from pydantic import (
    AfterValidator, AwareDatetime, BaseModel, ConfigDict, PlainSerializer, TypeAdapter, field_validator,
)


UTCDate = Annotated[
    AwareDatetime,
    AfterValidator(lambda value: value.astimezone(timezone.utc)),
    PlainSerializer(
        lambda value: value.isoformat(timespec="microseconds").replace("+00:00", "Z"),
        return_type=str,
        when_used="json",
    ),
]
_UTC_DATE = TypeAdapter(UTCDate)


_DATE_ONLY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _require_iso_timestamp(value):
    if value is not None:
        if not isinstance(value, str):
            raise ValueError("A date must be an ISO 8601 string")
        # IaaS APIs publish some dates without a time: they are read as midnight UTC.
        if _DATE_ONLY.match(value):
            value = f"{value}T00:00:00Z"
        try:
            datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("A date must be an ISO 8601 timestamp") from exc
    return value


def utc_timestamp(value: object) -> str:
    """Return the stored UTC form of an ISO 8601 timestamp with an offset."""
    return _UTC_DATE.dump_python(_UTC_DATE.validate_python(_require_iso_timestamp(value)), mode="json")


class VraDocument(BaseModel):
    model_config = ConfigDict(extra="allow")

    createdAt: UTCDate | None = None
    lastUpdatedAt: UTCDate | None = None
    updatedAt: UTCDate | None = None
    leaseExpireAt: UTCDate | None = None

    @field_validator("createdAt", "lastUpdatedAt", "updatedAt", "leaseExpireAt", mode="before")
    @classmethod
    def require_iso_timestamp(cls, value):
        return _require_iso_timestamp(value)
