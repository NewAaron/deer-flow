import type { Message } from "@langchain/langgraph-sdk";
import { expect, rs, test } from "@rstest/core";

import {
  bindToolCardRequest,
  readToolResultCard,
  selectToolCard,
} from "@/core/extensions/tool-cards";
import { getMessageGroups } from "@/core/messages/utils";

const marker = {
  version: 1 as const,
  namespace: "example-cards",
  cardId: "00000000-0000-4000-8000-000000000001",
  payload: { kind: "record" },
};
const message = {
  id: "result-1",
  type: "tool",
  name: "read_record",
  tool_call_id: "call-1",
  content: "Safe record summary",
  additional_kwargs: { deerflow_tool_card: marker },
} as Message;

test("only valid tool messages produce extension cards", () => {
  expect(readToolResultCard(message)).toEqual(marker);
  expect(readToolResultCard({ ...message, type: "ai" } as Message)).toBeNull();
  expect(
    readToolResultCard({ ...message, status: "error" } as Message),
  ).toBeNull();
  expect(
    readToolResultCard({
      ...message,
      additional_kwargs: {
        deerflow_tool_card: { ...marker, cardId: "invalid" },
      },
    }),
  ).toBeNull();
});

test("card registration must match namespace, exact tool and current viewer", () => {
  const renderer = {
    id: "record",
    toolNames: ["read_record"],
    mount: rs.fn(() => ({ dispose: rs.fn() })),
  };
  const entries = [
    {
      namespace: marker.namespace,
      viewer_id: "viewer-1",
      module: "example.v1",
      entry: "example",
      title: "Example",
      description: "",
      settings: { enabled: true },
      extension: {
        apiVersion: 1 as const,
        module: "example.v1",
        toolResultCards: [renderer],
      },
    },
  ];
  expect(
    selectToolCard(entries, marker, "read_record", "viewer-1")?.renderer,
  ).toBe(renderer);
  expect(
    selectToolCard(entries, marker, "read_record_extra", "viewer-1"),
  ).toBeUndefined();
  expect(
    selectToolCard(entries, marker, "read_record", "viewer-2"),
  ).toBeUndefined();
  expect(
    selectToolCard(
      entries,
      { ...marker, namespace: "other" },
      "read_record",
      "viewer-1",
    ),
  ).toBeUndefined();
});

test("card grouping preserves sibling tool calls and deduplicates the same card", () => {
  const ai = {
    id: "ai-1",
    type: "ai",
    content: "",
    tool_calls: [
      { id: "call-1", name: "read_record", args: {} },
      { id: "call-2", name: "other", args: {} },
    ],
  } as Message;
  const sibling = {
    ...message,
    id: "result-2",
    name: "other",
    tool_call_id: "call-2",
    additional_kwargs: {},
  } as Message;
  const groups = getMessageGroups([ai, message, message, sibling]);
  expect(
    groups.filter((group) => group.type === "assistant:tool-card"),
  ).toHaveLength(1);
  expect(
    groups.find((group) => group.type === "assistant:processing")?.messages,
  ).toContain(sibling);
});

test("thread request is POST-only, viewer-bound and rejects arbitrary URLs", async () => {
  const abort = new AbortController();
  const request = rs.fn(
    async (_input: RequestInfo | URL, _init?: RequestInit) =>
      new Response("{}"),
  );
  const call = bindToolCardRequest({
    threadId: "thread-1",
    viewerId: "viewer-1",
    allowedPaths: ["passage-videos"],
    signal: abort.signal,
    request,
    backendBase: "",
  });
  const path = `/api/threads/thread-1/passage-videos/${marker.cardId}`;
  await call(path, { method: "POST", body: "{}" });
  const headers = new Headers(request.mock.calls[0]![1]?.headers);
  expect(headers.get("X-Deerflow-Plugin-Viewer")).toBe("viewer-1");
  for (const invalid of [
    path.replace("thread-1", "thread-2"),
    `https://other.example${path}`,
    `${path}?token=anything`,
    path.replace("passage-videos", "unregistered"),
  ]) {
    await expect(call(invalid, { method: "POST" })).rejects.toThrow();
  }
  await expect(call(path, { method: "GET" })).rejects.toThrow();
  abort.abort();
  await expect(call(path, { method: "POST" })).rejects.toThrow();
  expect(request).toHaveBeenCalledTimes(1);
});
