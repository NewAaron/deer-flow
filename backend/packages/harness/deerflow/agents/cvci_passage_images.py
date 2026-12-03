"""Validate the metadata used to open a passage image in its original chat."""

from collections.abc import Sequence
from datetime import datetime
from re import fullmatch
from typing import Annotated, Literal, Self

from langchain_core.tools import BaseTool
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

CVCI_PASSAGE_IMAGES_TOOL = "cvci_get_passage_images"
CVCI_PASSAGE_IMAGES_MARKER = "cvci_passage_images"
CVCI_PASSAGE_IMAGES_CHANNEL = "cvci_passage_image_receipts"
CVCI_PASSAGE_IMAGES_TRUST_TAG = "deerflow_cvci_passage_images"
CVCI_CHECKPOINT_PASSAGES_TOOL = "cvci_query_checkpoint_passages"
CVCI_CHECKPOINT_IMAGES_FILTER_TRUST_TAG = "deerflow_cvci_checkpoint_images_filter"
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


def passage_images_prompt_section(tools: Sequence[BaseTool], *, deferred_names: frozenset[str]) -> str:
    """Guide passage image lookups using only the run's trusted CVCI tools."""
    image_names = (CVCI_PASSAGE_IMAGES_TOOL, f"cvci_{CVCI_PASSAGE_IMAGES_TOOL}")
    image_tool = next((tool.name for tool in tools if tool.name in image_names and (tool.metadata or {}).get(CVCI_PASSAGE_IMAGES_TRUST_TAG) is True), None)
    if image_tool is None:
        return ""

    list_names = (CVCI_CHECKPOINT_PASSAGES_TOOL, f"cvci_{CVCI_CHECKPOINT_PASSAGES_TOOL}")
    list_tool = next((tool.name for tool in tools if tool.name in list_names and (tool.metadata or {}).get(CVCI_CHECKPOINT_IMAGES_FILTER_TRUST_TAG) is True), None)
    lines = [
        "<cvci_passage_images>",
        f"- 用户要看过车抓拍图、近景图或车牌照时，包括「这条过车记录的照片」「前面选中的序号 1」这类回指，只要已确认对应的过车记录 ID，就把它原样作为 passageId 调用 `{image_tool}`。列表序号不能代替记录 ID。",
        "- 卡口的设备安装关系、设备为空或前文助手的结论都不能证明该过车有图或无图。仅当本轮图片工具返回明确为空的图片数组或 NO_RESULTS（提示该记录暂无可查看的抓拍图片）时，才说该记录无附件。权限、超时或其他错误要据实说明。",
    ]
    if list_tool:
        lines.append(
            f"- 要看图但尚无过车记录 ID 时，先用 `{list_tool}` 按已确认的卡口和时间定位，多条可能匹配时请用户确认。用户问哪些过车有抓拍图时，用同一列表工具沿用卡口、时间和 archive 条件，传 hasImages=true，按 imageTypes 报告命中的记录。"
        )
    else:
        lines.append("- 如果尚无已确认的过车记录 ID，请用户确认具体记录。")

    deferred = [f"`{name}`" for name in (image_tool, list_tool) if name and name in deferred_names]
    if deferred:
        lines.append(f"- 调用 {'、'.join(deferred)} 前，先用 `tool_search` 加载其工具定义。")
    return "\n".join([*lines, "</cvci_passage_images>"])
