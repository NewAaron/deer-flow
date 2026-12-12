"""A narrow tool-display projection; never a general graph-state rewrite hook.

Trusted extensions may replace display content/card metadata after one successful
downstream call. Tool identity, status and graph control flow remain host-owned.
Private card dictionaries must be declared by the middleware's state schema.
"""

from __future__ import annotations

import json
import re
from copy import deepcopy
from typing import Annotated, Any, get_args, get_origin, get_type_hints
from uuid import UUID

from langchain_core.messages import ToolMessage
from langgraph.types import Command

_MARKER = "deerflow_tool_card"
_PRIVATE_FIELD = re.compile(r"private_tool_card_[a-z][a-z0-9_]{0,47}\Z")
_MAX_BYTES = 256 * 1024


def detached_tool_result(result: Any) -> Any:
    """Extension-held references cannot mutate the captured downstream result."""
    return deepcopy(result) if isinstance(result, (ToolMessage, Command)) else result


def _plain_data(value: Any, depth: int = 0) -> None:
    if depth > 12:
        raise ValueError("Tool projection data exceeds its depth limit")
    if value is None or type(value) in (bool, int, float, str):
        return
    if type(value) is dict and len(value) <= 1000 and all(type(key) is str for key in value):
        for item in value.values():
            _plain_data(item, depth + 1)
        return
    if type(value) is list and len(value) <= 1000:
        for item in value:
            _plain_data(item, depth + 1)
        return
    raise ValueError("Tool projection requires bounded JSON data")


def _bounded_data(value: Any) -> Any:
    _plain_data(value)
    encoded = json.dumps(value, ensure_ascii=False, allow_nan=False)
    if len(encoded.encode("utf-8")) > _MAX_BYTES:
        raise ValueError("Tool projection data exceeds its byte limit")
    return json.loads(encoded)


def _private_fields(schema: type) -> set[str]:
    fields = set()
    for name, annotation in get_type_hints(schema, include_extras=True).items():
        if not _PRIVATE_FIELD.fullmatch(name):
            continue
        while get_origin(annotation) is Annotated:
            annotation = get_args(annotation)[0]
        args = get_args(annotation)
        if get_origin(annotation) is dict and len(args) == 2 and args[0] is str:
            nested = get_args(args[1])
            if get_origin(args[1]) is dict and len(nested) == 2 and nested == (str, Any):
                fields.add(name)
    return fields


def _message(original: ToolMessage, candidate: Any, request: Any) -> ToolMessage:
    if not isinstance(candidate, ToolMessage) or type(candidate) is not type(original):
        raise ValueError("Tool projection requires the original tool message type")
    call_id = getattr(request, "tool_call", {}).get("id")
    if not call_id or original.tool_call_id != call_id or candidate.tool_call_id != call_id:
        raise ValueError("Tool projection must retain the downstream tool call identity")
    excluded = {"content", "artifact", "additional_kwargs"}
    if original.model_dump(exclude=excluded) != candidate.model_dump(exclude=excluded):
        raise ValueError("Tool projection must retain tool identities and status")
    before = {key: value for key, value in original.additional_kwargs.items() if key != _MARKER}
    after = {key: value for key, value in candidate.additional_kwargs.items() if key != _MARKER}
    if before != after:
        raise ValueError("Tool projection may change only card display metadata")
    if candidate.artifact is not None and candidate.artifact != original.artifact:
        raise ValueError("Tool projection may only retain or remove the original artifact")
    content = candidate.content
    if not isinstance(content, str) and not (
        isinstance(content, list) and all(isinstance(block, str) or isinstance(block, dict) and set(block) == {"type", "text"} and block["type"] == "text" and isinstance(block["text"], str) for block in content)
    ):
        raise ValueError("Tool projection may replace only text display content")
    marker = candidate.additional_kwargs.get(_MARKER)
    if marker is not None:
        if not isinstance(marker, dict) or set(marker) != {"version", "namespace", "cardId", "payload"} or type(marker["version"]) is not int or marker["version"] != 1:
            raise ValueError("Invalid tool card marker")
        if not isinstance(marker["namespace"], str) or not re.fullmatch(r"[a-z][a-z0-9.-]{0,127}", marker["namespace"]) or not isinstance(marker["cardId"], str):
            raise ValueError("Invalid tool card identity")
        if str(UUID(marker["cardId"])) != marker["cardId"] or not isinstance(marker["payload"], dict):
            raise ValueError("Invalid tool card payload")
        _bounded_data(marker)
    _bounded_data(content)
    return candidate.model_copy(deep=True)


def validated_tool_result(original: Any, candidate: Any, request: Any, state_schema: type) -> Any:
    """Accept one display message and declared card dictionaries, or fail open.

    A downstream Command keeps its exact semantics; it cannot be reinterpreted as
    a display projection. A new Command cannot jump/resume or update other state.
    """
    if original == candidate:
        return original
    if not isinstance(original, ToolMessage):
        raise ValueError("Only a downstream tool message may be projected")
    if isinstance(candidate, ToolMessage):
        return _message(original, candidate, request)
    if not isinstance(candidate, Command) or candidate.graph is not None or candidate.goto or candidate.resume is not None:
        raise ValueError("Tool projection cannot change graph control flow")
    update = candidate.update
    if not isinstance(update, dict) or "messages" not in update:
        raise ValueError("Tool projection requires a message-only command")
    allowed = _private_fields(state_schema)
    if set(update) - {"messages"} - allowed:
        raise ValueError("Tool projection contains undeclared state updates")
    messages = update["messages"]
    if not isinstance(messages, list) or len(messages) != 1:
        raise ValueError("Tool projection must retain one tool message")
    projected = {"messages": [_message(original, messages[0], request)]}
    for key, value in update.items():
        if key == "messages":
            continue
        if not isinstance(value, dict) or len(value) > 100 or not all(isinstance(name, str) and isinstance(item, dict) for name, item in value.items()):
            raise ValueError("Private card state requires bounded dictionaries")
        projected[key] = _bounded_data(value)
    return Command(update=projected)
