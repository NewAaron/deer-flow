import type { Message } from "@langchain/langgraph-sdk";

import { fetch as authenticatedFetch } from "@/core/api/fetcher";
import { getBackendBaseURL } from "@/core/config";

import type { ToolResultCardContext } from "./contracts";
import type { LoadedContribution } from "./registry";

const UUID =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
export type ToolResultCardMarker = {
  version: 1;
  namespace: string;
  cardId: string;
  payload: Record<string, unknown>;
};

/** Only explicit successful tool results participate in the generic card slot. */
export function readToolResultCard(
  message: Message,
): ToolResultCardMarker | null {
  if (message.type !== "tool" || !message.name || message.status === "error")
    return null;
  const value: unknown = message.additional_kwargs?.deerflow_tool_card;
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const raw = value as Record<string, unknown>;
  if (
    raw.version !== 1 ||
    typeof raw.namespace !== "string" ||
    !/^[a-z][a-z0-9.-]{0,127}$/.test(raw.namespace) ||
    typeof raw.cardId !== "string" ||
    !UUID.test(raw.cardId) ||
    !raw.payload ||
    typeof raw.payload !== "object" ||
    Array.isArray(raw.payload)
  )
    return null;
  return {
    version: 1,
    namespace: raw.namespace,
    cardId: raw.cardId,
    payload: raw.payload as Record<string, unknown>,
  };
}

/** Neither a namespace nor a tool name alone authorizes a renderer. */
export function selectToolCard(
  entries: LoadedContribution[],
  marker: ToolResultCardMarker,
  toolName: string,
  viewerId?: string,
) {
  if (!viewerId) return undefined;
  for (const entry of entries) {
    if (
      entry.settings.enabled !== true ||
      entry.namespace !== marker.namespace ||
      entry.viewer_id !== viewerId
    )
      continue;
    const renderer = entry.extension?.toolResultCards?.find((item) =>
      item.toolNames.includes(toolName),
    );
    if (renderer) return { entry, renderer };
  }
  return undefined;
}

/** Bind session/CSRF, viewer and lifetime to one declared current-thread route. */
export function bindToolCardRequest({
  threadId,
  viewerId,
  allowedPaths,
  signal,
  request = authenticatedFetch,
  backendBase = getBackendBaseURL(),
}: {
  threadId: string;
  viewerId: string;
  allowedPaths: readonly string[];
  signal: AbortSignal;
  request?: (input: string, init?: RequestInit) => Promise<Response>;
  backendBase?: string;
}): ToolResultCardContext["request"] {
  const prefix = `/api/threads/${encodeURIComponent(threadId)}/`;
  const allowed = new Set(
    allowedPaths.filter((path) => /^[a-z][a-z0-9-]{0,63}$/.test(path)),
  );
  return async (path, init) => {
    signal.throwIfAborted();
    const tail =
      typeof path === "string" && path.startsWith(prefix)
        ? path.slice(prefix.length)
        : "";
    const parts = tail.split("/");
    if (
      init.method !== "POST" ||
      parts.length !== 2 ||
      !allowed.has(parts[0]!) ||
      !UUID.test(parts[1]!)
    )
      throw new Error("Thread request is not declared by this card");
    const combined = init.signal
      ? AbortSignal.any([signal, init.signal])
      : signal;
    combined.throwIfAborted();
    const response = await request(`${backendBase}${path}`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Deerflow-Plugin-Viewer": viewerId,
      },
      body: init.body,
      signal: combined,
      credentials: "include",
      cache: "no-store",
      redirect: "error",
    });
    combined.throwIfAborted();
    return response;
  };
}
