"""Read-only feature-flag endpoint for the frontend bootstrap.

Reports which optional features are exposed over HTTP so the frontend can gate
UI and avoid firing requests that the backend would reject. Config-only flags
read through ``get_config`` so edits to ``config.yaml`` take effect on the next
request, while startup-scoped capabilities report the runtime that actually
started.
"""

import asyncio
from time import monotonic
from typing import Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field

from app.gateway.auth.cvci import CvciAuthorizationError, get_cvci_authorization, read_session_reference
from app.gateway.browser_capability import browser_capability
from app.gateway.conversation_access import conversation_references_enabled
from app.gateway.deps import get_config
from app.gateway.routers.thread_activity import thread_activity_available
from app.gateway.run_models import MAX_CONVERSATION_REFERENCES
from deerflow.config.app_config import AppConfig
from deerflow.knowledge.providers import get_knowledge_capabilities
from deerflow.mcp.cleversee import PublicSearchTransportError
from deerflow.mcp.trusted_auth import cvci_oidc_enabled
from deerflow.scheduler.runtime import scheduler_tools_enabled
from deerflow.subagents.capacity import configured_subagent_max_running
from deerflow.tools.cvci_web_search import SearchBroker, configured_cleversee_search

router = APIRouter(prefix="/api", tags=["features"])


class AgentsApiFeature(BaseModel):
    """Availability of the custom-agent management API."""

    enabled: bool = Field(..., description="Whether the agents_api routes are exposed over HTTP")


class BrowserControlFeature(BaseModel):
    """Availability of live agentic browser control."""

    enabled: bool = Field(..., description="Whether the live browser routes and UI are available")


class McpTasksFeature(BaseModel):
    """Availability of the durable MCP task runtime."""

    enabled: bool = Field(..., description="Whether durable MCP task APIs and UI are available")


class SubagentBatchesFeature(BaseModel):
    """Persistence, worker, and process capacity for native-subagent batches."""

    enabled: bool = Field(..., description="Compatibility alias for worker_running")
    repository_available: bool = Field(..., description="Whether durable batch history APIs are available")
    worker_running: bool = Field(..., description="Whether this Gateway process is executing durable batch work")
    max_running: int = Field(..., description="Native subagent execution slots in this Gateway process")


class ConversationReferencesFeature(BaseModel):
    """Availability of explicit conversation references on run requests."""

    enabled: bool = Field(..., description="Whether the opt-in read_conversation tool is configured, so run requests may carry conversation_references")
    max_references: int = Field(..., description="Maximum conversation references accepted on one run request")


class KnowledgeBaseFeature(BaseModel):
    """Availability of capability-driven retrieval scope selection in chat."""

    scope_selection_enabled: bool = Field(
        ...,
        description="Whether chat may select a per-message knowledge retrieval scope",
    )


class ScheduledTasksFeature(BaseModel):
    """Availability of scheduled tasks in this Gateway process."""

    available: bool = Field(..., description="Whether the scheduled-task APIs have persistence (tasks can be listed and managed)")
    running: bool = Field(..., description="Whether this process's scheduler poller is running, so tasks run on schedule and new tasks can be created")
    tool_enabled: bool = Field(..., description="Whether chats can create and manage tasks and scheduled runs can stop their own schedule")
    min_interval_seconds: int = Field(..., description="Shortest interval and earliest one-time delay, in seconds")
    group_notifications: bool = Field(..., description="Whether scheduled tasks support explicitly selected group notifications")


class ThreadActivityFeature(BaseModel):
    """Availability of the activity feed and per-user read markers."""

    available: bool = Field(..., description="Whether GET /api/thread-activity, POST /api/threads/{thread_id}/read and the thread search `unread` field work (SQL persistence)")


class AssistantDisplayFeature(BaseModel):
    """Presentation settings for assistant messages."""

    show_reasoning: bool = Field(..., description="Whether the chat UI displays model reasoning")


SearchHealth = Literal["ready", "unavailable", "unconfigured", "unknown", "auth_error", "rate_limited"]


class WebSearchHealth(BaseModel):
    cleversee: SearchHealth
    official_bridge: SearchHealth


class WebSearchFeature(BaseModel):
    """Availability of public web search in the CVCI chat."""

    available: bool = Field(..., description="Whether the platform search provider has credentials")
    health: WebSearchHealth = Field(default_factory=lambda: WebSearchHealth(cleversee="unknown", official_bridge="unknown"))


class FeaturesResponse(BaseModel):
    """Frontend-facing feature availability flags."""

    agents_api: AgentsApiFeature
    browser_control: BrowserControlFeature
    mcp_tasks: McpTasksFeature
    subagent_batches: SubagentBatchesFeature
    conversation_references: ConversationReferencesFeature
    knowledge_base: KnowledgeBaseFeature
    scheduled_tasks: ScheduledTasksFeature
    thread_activity: ThreadActivityFeature
    assistant_display: AssistantDisplayFeature
    web_search: WebSearchFeature | None = None


@router.get(
    "/features",
    response_model=FeaturesResponse,
    response_model_exclude_none=True,
    summary="List Feature Flags",
    description="Report which optional features are available, so the frontend can gate UI before issuing requests.",
)
async def list_features(request: Request, response: Response, config: AppConfig = Depends(get_config)) -> FeaturesResponse:
    """Return availability of optional frontend features."""
    response.headers["Cache-Control"] = "no-store"
    browser = browser_capability(config)
    subagent_batch_worker_running = bool(getattr(request.app.state, "subagent_batches_available", False))
    return FeaturesResponse(
        agents_api=AgentsApiFeature(enabled=config.agents_api.enabled),
        browser_control=BrowserControlFeature(enabled=browser.available),
        # MCP task bindings and the submitter are startup-scoped. Report the
        # capability that actually started rather than a hot-reloaded config
        # value that would require a Gateway restart to take effect.
        mcp_tasks=McpTasksFeature(enabled=bool(getattr(request.app.state, "mcp_tasks_available", False))),
        subagent_batches=SubagentBatchesFeature(
            # Keep the historical `enabled` field as a compatibility alias
            # while exposing read persistence independently from execution.
            # A stopped/disabled worker must not hide durable history/export.
            enabled=subagent_batch_worker_running,
            repository_available=getattr(request.app.state, "subagent_batch_repo", None) is not None,
            worker_running=subagent_batch_worker_running,
            max_running=configured_subagent_max_running(),
        ),
        # Same predicate as run admission (``prepare_conversation_reader``), read
        # through ``get_config`` so enabling the tool in config.yaml shows up
        # without a restart. A UI with no entry point still needs no change here.
        conversation_references=ConversationReferencesFeature(
            enabled=conversation_references_enabled(config),
            max_references=MAX_CONVERSATION_REFERENCES,
        ),
        knowledge_base=KnowledgeBaseFeature(
            scope_selection_enabled=_knowledge_scope_selection_enabled(config, getattr(request.app.state, "extensions", None)),
        ),
        scheduled_tasks=_scheduled_tasks_feature(request, config),
        # Startup-scoped: the read repository exists only with SQL persistence.
        thread_activity=ThreadActivityFeature(available=thread_activity_available(request.app.state)),
        assistant_display=AssistantDisplayFeature(show_reasoning=await _show_reasoning(request)),
        web_search=await _web_search_feature(request),
    )


async def _web_search_feature(request: Request) -> WebSearchFeature | None:
    if not cvci_oidc_enabled():
        return None
    if get_cvci_authorization(request) is None or read_session_reference(request) is None:
        return WebSearchFeature(available=False)
    provider, broker = await asyncio.gather(configured_cleversee_search(), asyncio.to_thread(SearchBroker.from_environment))
    # Store only health and the identity of the current configuration. A
    # credential change invalidates the cached probe immediately.
    signature = (hash(provider), hash(broker)) if all(item is None or getattr(type(item), "__hash__", None) for item in (provider, broker)) else None
    cached = getattr(request.app.state, "web_search_health_cache", None)
    now = monotonic()
    if signature is not None and cached and cached[0] == signature and cached[1] > now:
        health = cached[2]
    else:
        cleversee, official_bridge = await asyncio.gather(
            _probe_search_health(provider, "probe"),
            _probe_search_health(broker, "available"),
        )
        health = WebSearchHealth(cleversee=cleversee, official_bridge=official_bridge)
        request.app.state.web_search_health_cache = (signature, now + 15, health)
    return WebSearchFeature(available=provider is not None, health=health)


async def _probe_search_health(connection, method: str) -> SearchHealth:
    if connection is None:
        return "unconfigured"
    try:
        async with asyncio.timeout(4):
            return "ready" if await getattr(connection, method)() else "unavailable"
    except PublicSearchTransportError as exc:
        if exc.reason == "provider_auth":
            return "auth_error"
        if exc.reason == "rate_limited":
            return "rate_limited"
        return "unavailable"
    except Exception:
        return "unavailable"


async def _show_reasoning(request: Request) -> bool:
    if not cvci_oidc_enabled():
        return True

    authorization = get_cvci_authorization(request)
    if authorization is None:
        return False

    try:
        return await authorization.show_reasoning()
    except CvciAuthorizationError:
        return False


def _scheduled_tasks_feature(request: Request, config: AppConfig) -> ScheduledTasksFeature:
    # Repository and service are startup-scoped (same rationale as mcp_tasks):
    # report what this process actually started.
    state = request.app.state
    service = getattr(state, "scheduled_task_service", None)
    running = bool(getattr(service, "is_running", False))
    scheduler = getattr(config, "scheduler", None)
    repository_available = getattr(state, "scheduled_task_repo", None) is not None
    return ScheduledTasksFeature(
        available=repository_available,
        running=running,
        tool_enabled=running and scheduler_tools_enabled(config),
        min_interval_seconds=int(getattr(scheduler, "min_once_delay_seconds", 60)),
        group_notifications=repository_available and bool(getattr(getattr(config, "channel_connections", None), "enabled", False)),
    )


def _knowledge_scope_selection_enabled(config: AppConfig, extensions=None) -> bool:
    """Selection UI requires both a catalog and dataset filtering."""
    settings = config.knowledge_base
    if not settings.enabled or not settings.scope_selection_enabled:
        return False
    capabilities = get_knowledge_capabilities(config, extensions=extensions)
    return capabilities.supports("catalog") and capabilities.supports("dataset_filter")
