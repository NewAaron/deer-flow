"""Join server-owned answer-map receipts to immutable message history."""

import logging
from collections.abc import Mapping
from typing import Any

from langchain_core.messages import AIMessage

from app.gateway.deps import get_checkpointer, get_run_event_store
from deerflow.agents.answer_map import digest
from deerflow.agents.cvci_maps import CVCI_MAP_MARKER, CVCI_MAPS_CHANNEL, _is_uuid, answer_maps_enabled
from deerflow.utils.llm_text import extract_response_text, strip_think_blocks

logger = logging.getLogger(__name__)


def _bound_rows(maps, thread_id):
    result = {}
    for map_id, entry in maps.items():
        if _is_uuid(map_id) and isinstance(entry, Mapping) and entry.get("version") == 2 and entry.get("threadId") == thread_id and isinstance(entry.get("messageId"), str):
            result.setdefault(entry["messageId"], {})[map_id] = entry
    return result


def _answer_digest(content):
    return digest(strip_think_blocks(extract_response_text(content)))


async def archived_answer_matches(request, owner, thread, entry):
    """After context summarization, verify the receipt against the owner's indexed journal row."""
    identity = f"message:{entry['messageId']}"
    store = get_run_event_store(request)
    seq = (await store.get_message_seqs(thread, [identity], user_id=owner)).get(identity)
    if seq is None:
        return False
    rows = await store.list_messages(thread, after_seq=seq - 1, before_seq=seq + 1, limit=1, user_id=owner)
    content = rows[0].get("content") if rows and rows[0]["seq"] == seq else None
    return (
        isinstance(content, Mapping)
        and content.get("type") == "ai"
        and content.get("id") == entry["messageId"]
        and not content.get("tool_calls")
        and not (content.get("additional_kwargs") or {}).get("hide_from_ui")
        and _answer_digest(content.get("content", "")) == entry.get("answerDigest")
    )


def _marker(entry_id):
    return {"version": 2, "mapId": entry_id}


async def project_answer_map_markers(request, thread_id: str, rows: list[dict[str, Any]]) -> None:
    """The model journals its AI event before after_agent can stamp the final message.

    Read only the ordinary (non-delta) receipt channel from the checkpoint root.
    Never rehydrate the compiled graph, add an event, or change its sequence.
    """
    ai = [row for row in rows if isinstance(row.get("content"), dict) and row["content"].get("type") == "ai" and not row["content"].get("tool_calls")]
    if not ai:
        return
    receipts = {}
    if answer_maps_enabled():
        try:
            head = await get_checkpointer(request).aget_tuple({"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}})
            maps = (getattr(head, "checkpoint", None) or {}).get("channel_values", {}).get(CVCI_MAPS_CHANNEL)
            if isinstance(maps, Mapping):
                receipts = _bound_rows(maps, thread_id)
        except Exception:
            # Maps are optional. A transient checkpoint failure must not break
            # ordinary chat, re-expose an expired card, or log answer content.
            logger.warning("Could not read answer-map references for this history page")
    for row in ai:
        payload = row["content"]
        kwargs = payload.get("additional_kwargs") or {}
        if not isinstance(kwargs, dict):
            continue
        original = kwargs.get(CVCI_MAP_MARKER)
        message_id = payload.get("id")
        candidates = receipts.get(message_id, {}) if isinstance(message_id, str) else {}
        chosen = None
        if candidates and not kwargs.get("hide_from_ui"):
            content_digest = _answer_digest(payload.get("content", ""))
            matches = [i for i, r in candidates.items() if r.get("answerDigest") == content_digest]
            if isinstance(original, dict) and any(original == _marker(i) for i in matches):
                chosen = original
            elif original is None and len(matches) == 1:
                chosen = _marker(matches[0])
        if chosen != original:
            clean = {k: v for k, v in kwargs.items() if k != CVCI_MAP_MARKER}
            if chosen:
                clean[CVCI_MAP_MARKER] = chosen
            row["content"] = {**payload, "additional_kwargs": clean}


def branch_answer_maps(values, parent: str, branch: str, *, same_owner: bool):
    """Copy only matching, inherited v2 receipts to the new owner's chat.

    Each read still reauthorizes its business sources and checks the branch's
    own attachment files. Old v1 tool cards keep their original scope.
    """
    maps = values.get(CVCI_MAPS_CHANNEL)
    if not isinstance(maps, dict) or not any(isinstance(r, dict) and r.get("version") == 2 for r in maps.values()):
        return values
    copied = {i: r for i, r in maps.items() if not isinstance(r, dict) or r.get("version") != 2}
    bound = _bound_rows(maps, parent) if same_owner else {}
    messages = []
    for msg in values.get("messages", []):
        record = msg.model_dump() if isinstance(msg, AIMessage) else msg
        if isinstance(record, Mapping) and record.get("type") == "ai":
            kw = record.get("additional_kwargs") or {}
            marker = kw.get(CVCI_MAP_MARKER) if isinstance(kw, Mapping) else None
            if isinstance(marker, Mapping) and marker.get("version") == 2:
                i = marker.get("mapId")
                entry = bound.get(record.get("id"), {}).get(i) if isinstance(i, str) else None
                if entry and marker == _marker(i) and entry.get("answerDigest") == _answer_digest(record.get("content", "")):
                    copied[i] = {**entry, "threadId": branch}
                else:
                    update = {"additional_kwargs": {k: v for k, v in kw.items() if k != CVCI_MAP_MARKER}}
                    msg = msg.model_copy(update=update) if isinstance(msg, AIMessage) else {**msg, **update}
        messages.append(msg)
    return {**values, "messages": messages, CVCI_MAPS_CHANNEL: copied}
