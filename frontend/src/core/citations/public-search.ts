import type { Message } from "@langchain/langgraph-sdk";

import { getMessageRunId } from "../messages/run-duration";
import { isErrorToolMessage } from "../messages/tool-error";
import { extractTextFromMessage, hasContent } from "../messages/utils";

import { normalizeUrl } from "./sources";

interface ImageSource {
  source: string;
  title: string;
}

export interface PublicSearchImage extends ImageSource {
  path: string;
}

export interface PublicSearchEvidence {
  runId: string;
  urls: ReadonlySet<string>;
  images: PublicSearchImage[];
  imageSources: ImageSource[];
  imageOwner?: string | Message;
}

const imagePath =
  /^\/mnt\/user-data\/workspace\/public-images\/[a-f0-9]{32}\.jpg$/;

function readEvidence(
  message: Message,
  callRunId?: string,
): PublicSearchEvidence | null {
  if (message.type !== "tool" || isErrorToolMessage(message)) return null;
  let value: unknown;
  try {
    value = JSON.parse(extractTextFromMessage(message));
  } catch {
    return null;
  }
  if (!value || typeof value !== "object") return null;
  const result = value as Record<string, unknown>;
  const owner = getMessageRunId(message);
  const runId = result.run_id ?? owner ?? callRunId;
  if (
    typeof runId !== "string" ||
    !runId ||
    (owner && owner !== runId) ||
    (callRunId && callRunId !== runId)
  )
    return null;
  const urls = new Set<string>();
  if (result.status === "matched" && Array.isArray(result.results)) {
    for (const row of result.results) {
      if (typeof row?.url !== "string" || typeof row.title !== "string")
        continue;
      const url = normalizeUrl(row.url);
      if (url) urls.add(url);
    }
  }
  const images = new Map<string, PublicSearchImage>();
  if (result.image_status === "matched" && Array.isArray(result.images)) {
    for (const row of result.images) {
      if (
        typeof row?.path !== "string" ||
        !imagePath.test(row.path) ||
        typeof row.source_url !== "string" ||
        typeof row.title !== "string" ||
        !row.title.trim()
      )
        continue;
      const source = normalizeUrl(row.source_url);
      if (source)
        images.set(row.path, {
          path: row.path,
          title: row.title.trim(),
          source,
        });
    }
  }
  const imageSources = new Map<string, ImageSource>();
  if (
    result.image_status === "unavailable" &&
    Array.isArray(result.image_sources)
  ) {
    for (const row of result.image_sources) {
      if (
        typeof row?.source_url !== "string" ||
        !/^https?:\/\/[^\s/\\]+/i.test(row.source_url) ||
        typeof row.title !== "string" ||
        !row.title.trim()
      )
        continue;
      const source = normalizeUrl(row.source_url);
      if (!source || imageSources.has(source)) continue;
      imageSources.set(source, { source, title: row.title.trim() });
      if (imageSources.size === 3) break;
    }
  }
  return {
    runId,
    urls,
    images: [...images.values()],
    imageSources: [...imageSources.values()],
  };
}

/** A tool result can only supply evidence to later answers in the same user turn. */
export function publicSearchEvidenceByMessage(messages: readonly Message[]) {
  const mapped = new Map<string | Message, PublicSearchEvidence>();
  const calls = new Map<string, string | undefined>();
  let evidence: PublicSearchEvidence | null = null;
  for (const message of messages) {
    if (message.type === "human") {
      calls.clear();
      evidence = null;
    }
    const runId = getMessageRunId(message);
    if (runId && evidence && evidence.runId !== runId) evidence = null;
    if (message.type === "ai") {
      for (const call of message.tool_calls ?? []) {
        if (call.name === "web_search" && call.id) calls.set(call.id, runId);
      }
      if (evidence) {
        const key = message.id ?? message;
        mapped.set(key, evidence);
        if (
          (evidence.images.length || evidence.imageSources.length) &&
          !message.tool_calls?.length &&
          hasContent(message)
        ) {
          evidence.imageOwner = key;
        }
      }
    }
    if (
      message.type === "tool" &&
      message.tool_call_id &&
      (message.name === "web_search" ||
        (!message.name && calls.has(message.tool_call_id)))
    ) {
      evidence = readEvidence(message, calls.get(message.tool_call_id));
    }
  }
  return mapped;
}
