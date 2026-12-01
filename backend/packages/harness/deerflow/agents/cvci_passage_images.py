"""Validate the metadata used to open a passage image in its original chat."""

from datetime import datetime
from re import fullmatch
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

CVCI_PASSAGE_IMAGES_TOOL = "cvci_get_passage_images"
CVCI_PASSAGE_IMAGES_MARKER = "cvci_passage_images"
CVCI_PASSAGE_IMAGES_CHANNEL = "cvci_passage_image_receipts"
CVCI_PASSAGE_IMAGES_TRUST_TAG = "deerflow_cvci_passage_images"
MAX_PASSAGE_IMAGE_BYTES = 5 * 1024 * 1024

PassageImageType = Literal["OVERVIEW", "CLOSE_UP", "PLATE"]
PassageStorageType = Literal["LOCAL", "LINK"]


class PassageImageSlot(BaseModel):
    """One available attachment; locator information stays with CVCI."""

    model_config = ConfigDict(strict=True, extra="forbid")

    imageType: PassageImageType
    storageType: PassageStorageType


class PassageImages(BaseModel):
    """The bounded metadata contract returned by the trusted CVCI tool."""

    model_config = ConfigDict(strict=True, extra="forbid")

    passageId: Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]{0,18}$")]
    checkpointName: Annotated[str, StringConstraints(max_length=512)] | None = None
    occurredAt: Annotated[str, StringConstraints(max_length=64)]
    images: Annotated[list[PassageImageSlot], Field(min_length=1, max_length=3)]

    @field_validator("passageId")
    @classmethod
    def validate_passage_id(cls, value: str) -> str:
        if int(value) > 2**63 - 1:
            raise ValueError("Passage ID exceeds the CVCI long range")
        return value

    @field_validator("occurredAt")
    @classmethod
    def validate_occurred_at(cls, value: str) -> str:
        if not fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?(?:Z|[+-][0-9]{2}:[0-9]{2})", value):
            raise ValueError("Passage capture time requires an RFC3339 timestamp")
        datetime.fromisoformat(value)
        return value

    @model_validator(mode="after")
    def distinct_slots(self) -> Self:
        if len({slot.imageType for slot in self.images}) != len(self.images):
            raise ValueError("A passage image type can appear only once")
        return self


class PassageImageReceipt(PassageImages):
    """Server-owned state used to reopen a card in its originating thread."""

    threadId: str
