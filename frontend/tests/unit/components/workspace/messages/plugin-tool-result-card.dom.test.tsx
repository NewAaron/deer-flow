import type { Message } from "@langchain/langgraph-sdk";
import { afterEach, expect, rs, test } from "@rstest/core";
import { cleanup, render, screen } from "@testing-library/react";

import { PluginToolResultCard } from "@/components/workspace/messages/plugin-tool-result-card";
import type { ToolResultCardContext } from "@/core/extensions/contracts";
import type { LoadedContribution } from "@/core/extensions/registry";

const state = rs.hoisted(() => ({
  viewer: "viewer-1",
  entries: [] as LoadedContribution[],
}));
rs.mock("@/core/auth/AuthProvider", () => ({
  useAuth: () => ({ user: { id: state.viewer } }),
}));
rs.mock("@/core/extensions/hooks", () => ({
  useFrontendExtensions: () => ({ data: state.entries }),
  useFrontendServices: () => ({
    showMessage: rs.fn(),
    conversationText: rs.fn(),
  }),
}));
rs.mock("@/core/i18n/hooks", () => ({ useI18n: () => ({ locale: "zh-CN" }) }));
rs.mock("@/components/workspace/messages/markdown-content", () => ({
  MarkdownContent: ({ content }: { content: string }) => <p>{content}</p>,
}));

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
  content: "安全工具结果",
} as Message;
function install(
  mount: (
    root: HTMLElement,
    context: ToolResultCardContext,
  ) => { dispose: () => void },
) {
  state.viewer = "viewer-1";
  state.entries = [
    {
      namespace: marker.namespace,
      viewer_id: "viewer-1",
      module: "example.v1",
      entry: "example",
      title: "Example",
      description: "",
      settings: { enabled: true },
      extension: {
        apiVersion: 1,
        module: "example.v1",
        toolResultCards: [{ id: "record", toolNames: ["read_record"], mount }],
      },
    },
  ];
}
const card = (threadId = "thread-1") => (
  <PluginToolResultCard
    threadId={threadId}
    message={message}
    marker={{ ...marker, payload: { ...marker.payload } }}
  />
);
afterEach(() => {
  cleanup();
  state.entries = [];
  rs.restoreAllMocks();
});

test("missing or viewer-mismatched renderers preserve the original tool text", () => {
  const mount = rs.fn(() => ({ dispose: rs.fn() }));
  install(mount);
  state.viewer = "viewer-2";
  const result = render(card());
  expect(screen.getByText("安全工具结果")).toBeTruthy();
  expect(mount).not.toHaveBeenCalled();
  state.entries = [];
  result.rerender(card());
  expect(screen.getByText("安全工具结果")).toBeTruthy();
});

test("stable result metadata does not remount, while thread and viewer changes abort and dispose", () => {
  const signals: AbortSignal[] = [];
  const dispose = rs.fn();
  const mount = rs.fn((root: HTMLElement, context: ToolResultCardContext) => {
    signals.push(context.signal);
    root.textContent = "CARD";
    return { dispose };
  });
  install(mount);
  const result = render(card());
  result.rerender(card());
  expect(mount).toHaveBeenCalledTimes(1);
  expect(screen.queryByText("安全工具结果")).toBeNull();
  result.rerender(card("thread-2"));
  expect(signals[0]?.aborted).toBe(true);
  expect(dispose).toHaveBeenCalledTimes(1);
  expect(mount).toHaveBeenCalledTimes(2);
  state.viewer = "viewer-2";
  result.rerender(card("thread-2"));
  expect(signals[1]?.aborted).toBe(true);
  expect(dispose).toHaveBeenCalledTimes(2);
  expect(screen.getByText("安全工具结果")).toBeTruthy();
});

test("a failed extension mount removes partial UI and falls back without exposing errors", () => {
  install((root) => {
    root.textContent = "PARTIAL";
    throw new Error("internal-sensitive-value");
  });
  const result = render(card());
  expect(screen.getByText("安全工具结果")).toBeTruthy();
  expect(result.container.textContent).not.toContain(
    "internal-sensitive-value",
  );
  expect(
    result.container.querySelector("div")?.shadowRoot?.textContent ?? "",
  ).not.toContain("PARTIAL");
});
