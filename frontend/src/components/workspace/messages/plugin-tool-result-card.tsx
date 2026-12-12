"use client";

import type { Message } from "@langchain/langgraph-sdk";
import { useEffect, useRef, useState } from "react";

import { useAuth } from "@/core/auth/AuthProvider";
import {
  useFrontendExtensions,
  useFrontendServices,
} from "@/core/extensions/hooks";
import { bindFrontendServices } from "@/core/extensions/services";
import {
  bindToolCardRequest,
  selectToolCard,
  type ToolResultCardMarker,
} from "@/core/extensions/tool-cards";
import { useI18n } from "@/core/i18n/hooks";
import { extractTextFromMessage } from "@/core/messages/utils";

import { MarkdownContent } from "./markdown-content";

/** Optional installed renderer; missing/disabled/broken extensions retain tool text. */
export function PluginToolResultCard({
  threadId,
  message,
  marker,
}: {
  threadId: string;
  message: Message;
  marker: ToolResultCardMarker;
}) {
  const query = useFrontendExtensions();
  const { user } = useAuth();
  const { locale } = useI18n();
  const services = useFrontendServices();
  const servicesRef = useRef(services);
  servicesRef.current = services;
  const ref = useRef<HTMLDivElement>(null);
  const selected = selectToolCard(
    query.data ?? [],
    marker,
    message.name ?? "",
    user?.id,
  );
  const entry = selected?.entry;
  const renderer = selected?.renderer;
  const [failedMount, setFailedMount] = useState<{
    key: string;
    entry: typeof entry;
  }>();
  const payload = JSON.stringify(marker.payload);
  const key = `${user?.id}:${threadId}:${marker.namespace}:${marker.cardId}:${payload}`;
  const messageId = message.id;
  useEffect(() => {
    if (!ref.current || !entry || !renderer || !user?.id) return;
    const abort = new AbortController();
    const shadow =
      ref.current.shadowRoot ?? ref.current.attachShadow({ mode: "open" });
    const root = document.createElement("div");
    shadow.replaceChildren(root);
    let controller: { dispose: () => void } | undefined;
    const cleanup = () => {
      if (abort.signal.aborted) return;
      abort.abort();
      try {
        controller?.dispose();
      } catch {
        /* Isolate extension teardown. */
      }
      root.remove();
    };
    try {
      controller = renderer.mount(root, {
        namespace: entry.namespace,
        locale,
        settings: entry.settings,
        threadId,
        messageId,
        payload: JSON.parse(payload) as Record<string, unknown>,
        signal: abort.signal,
        callBackend: bindFrontendServices(
          servicesRef.current,
          entry,
          abort.signal,
        ).callBackend,
        request: bindToolCardRequest({
          threadId,
          viewerId: user.id,
          allowedPaths: renderer.threadRequests ?? [],
          signal: abort.signal,
        }),
      });
      if (typeof controller?.dispose !== "function")
        throw new Error("Invalid card controller");
    } catch {
      cleanup();
      setFailedMount({ key, entry });
    }
    return cleanup;
  }, [entry, renderer, locale, threadId, messageId, payload, key, user?.id]);
  return (
    <div className="w-full">
      {(!selected ||
        (failedMount?.key === key && failedMount.entry === entry)) && (
        <MarkdownContent
          content={extractTextFromMessage(message)}
          isLoading={false}
        />
      )}
      <div ref={ref} />
    </div>
  );
}
