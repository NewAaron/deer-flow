"""Schemas used to capture and reopen a CVCI permit original in its chat."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

CVCI_PERMIT_ORIGINAL_TOOL = "cvci_get_permit_original"
CVCI_PERMIT_ORIGINAL_MARKER = "cvci_permit_original"
CVCI_PERMIT_ORIGINAL_CHANNEL = "cvci_permit_originals"
CVCI_PERMIT_ORIGINAL_TRUST_TAG = "deerflow_cvci_permit_original"
MAX_PERMIT_ORIGINAL_BYTES = 20 * 1024 * 1024

CanonicalUuid = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")]
PermitMediaType = Literal["application/pdf", "image/png", "image/jpeg"]


class PermitOriginal(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    permitKind: Literal["TRANSPORT", "DISPOSAL"]
    permitId: CanonicalUuid
    permitCode: Annotated[str, StringConstraints(max_length=255)] | None = None
    fileId: CanonicalUuid
    filename: Annotated[str, StringConstraints(min_length=1, max_length=255)]
    mediaType: PermitMediaType
    sizeBytes: Annotated[int, Field(gt=0, le=MAX_PERMIT_ORIGINAL_BYTES)]

    @field_validator("filename")
    @classmethod
    def validate_filename(cls, value: str) -> str:
        if value in {".", ".."} or not value.strip() or any(char in "/\\" or ord(char) < 32 or ord(char) == 127 for char in value):
            raise ValueError("Invalid original filename")
        return value


class PermitOriginalReceipt(PermitOriginal):
    threadId: str
