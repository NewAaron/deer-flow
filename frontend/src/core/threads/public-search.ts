import { fetch } from "../api/fetcher";
import { getBackendBaseURL } from "../config";

const phases = [
  "not_requested",
  "authorized",
  "clarifying",
  "searching",
  "finished",
  "blocked",
] as const;

const reasons = [
  "off",
  "not_needed",
  "local_only",
  "session_required",
  "unconfigured",
  "missing_subject",
  "private_input",
  "planning_failed",
  "transport_unavailable",
  "timeout",
  "provider_auth",
  "rate_limited",
  "budget_exhausted",
  "no_match",
  "no_verifiable_award",
  "matched",
  "cancelled",
] as const;

export type PublicSearchPhase = (typeof phases)[number];
const imageStatuses = [
  "not_requested",
  "matched",
  "no_match",
  "unavailable",
  "original_unverified",
] as const;
export type PublicImageStatus = (typeof imageStatuses)[number];
export type PublicSearchReason = (typeof reasons)[number];
export type PublicSearchProvider = "cleversee" | "official_bridge";
export type PublicSearchHealth =
  | "ready"
  | "unavailable"
  | "unconfigured"
  | "unknown"
  | "auth_error"
  | "rate_limited";

export interface PublicSearchFeature {
  available: boolean;
  health?: Record<PublicSearchProvider, PublicSearchHealth>;
}

export interface PublicSearchStatus {
  type: "public_search_status";
  run_id: string;
  revision: number;
  requested: boolean;
  authorized: boolean;
  phase: PublicSearchPhase;
  reason: PublicSearchReason | null;
  provider: PublicSearchProvider | null;
  query_count: number;
  attempt_count: number;
  retry_count: number;
  result_count: number;
  image_status?: PublicImageStatus;
  image_count?: number;
}

export interface PublicSearchPermissionScope {
  userId: string;
  threadId: string;
}

export function hasPublicSearchPermission(
  selection: PublicSearchPermissionScope | null,
  userId: string | undefined,
  threadId: string,
): boolean {
  return selection?.userId === userId && selection?.threadId === threadId;
}

function isOneOf<T extends string>(
  value: unknown,
  options: readonly T[],
): value is T {
  return (
    typeof value === "string" && options.some((option) => option === value)
  );
}

function isCount(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

export function parsePublicSearchStatus(
  value: unknown,
): PublicSearchStatus | null {
  if (typeof value !== "object" || value === null) return null;
  const status = value as Record<string, unknown>;
  if (
    status.type !== "public_search_status" ||
    typeof status.run_id !== "string" ||
    !status.run_id ||
    typeof status.requested !== "boolean" ||
    typeof status.authorized !== "boolean" ||
    !isOneOf(status.phase, phases) ||
    (status.reason !== null && !isOneOf(status.reason, reasons)) ||
    !isCount(status.revision) ||
    !isCount(status.query_count) ||
    !isCount(status.attempt_count) ||
    !isCount(status.retry_count) ||
    !isCount(status.result_count)
  ) {
    return null;
  }
  return {
    type: status.type,
    run_id: status.run_id,
    revision: status.revision,
    requested: status.requested,
    authorized: status.authorized,
    phase: status.phase,
    reason:
      status.reason === "matched" && status.result_count === 0
        ? "no_match"
        : status.reason,
    provider:
      status.provider === "cleversee" || status.provider === "official_bridge"
        ? status.provider
        : null,
    query_count: status.query_count,
    attempt_count: status.attempt_count,
    retry_count: status.retry_count,
    result_count: status.result_count,
    ...(isOneOf(status.image_status, imageStatuses) &&
    isCount(status.image_count)
      ? { image_status: status.image_status, image_count: status.image_count }
      : {}),
  };
}

export function latestPublicSearchStatus(
  current: PublicSearchStatus | null | undefined,
  incoming: PublicSearchStatus | null | undefined,
): PublicSearchStatus | null {
  if (
    incoming &&
    (!current ||
      (current.run_id === incoming.run_id &&
        incoming.revision > current.revision))
  ) {
    return incoming;
  }
  return current ?? null;
}

export function readPublicSearchHistory(
  value: unknown,
  runId: string,
): PublicSearchStatus | null {
  if (!Array.isArray(value)) return null;
  let latest: PublicSearchStatus | null = null;
  for (const row of value) {
    if (row?.event_type !== "run.public_search") continue;
    let content: unknown = row.content;
    if (typeof content === "string") {
      try {
        content = JSON.parse(content);
      } catch {
        continue;
      }
    }
    const status = parsePublicSearchStatus(content);
    if (status?.run_id === runId) {
      latest = latestPublicSearchStatus(latest, status);
    }
  }
  return latest;
}

export const publicSearchHistoryKey = (threadId: string) =>
  ["public-search-status", threadId] as const;

export function publicSearchStatusQuery(threadId: string, runId: string) {
  return {
    queryKey: [...publicSearchHistoryKey(threadId), runId] as const,
    staleTime: 60_000,
    queryFn: async ({ signal }: { signal: AbortSignal }) => {
      const response = await fetch(
        `${getBackendBaseURL()}/api/threads/${encodeURIComponent(threadId)}/runs/${encodeURIComponent(runId)}/events?event_types=run.public_search`,
        { signal },
      );
      if (response.status === 404) return null;
      if (!response.ok) throw new Error("Public search status unavailable");
      return readPublicSearchHistory(await response.json(), runId);
    },
  };
}
