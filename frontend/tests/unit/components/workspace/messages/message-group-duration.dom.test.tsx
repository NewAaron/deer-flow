import type { Message } from "@langchain/langgraph-sdk";
import { afterEach, expect, it, rs } from "@rstest/core";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import { MessageGroup } from "@/components/workspace/messages/message-group";
import { AssistantReasoningVisibilityContext } from "@/core/features/assistant-display";
import { I18nContext } from "@/core/i18n/context";
import { enUS } from "@/core/i18n/locales/en-US";

import { FlipDisplay as StaticFlipDisplay } from "../../../helpers/flip-display";

rs.mock("@/components/workspace/artifacts", () => ({
  useArtifacts: () => ({ artifacts: [], autoOpen: false, autoSelect: false }),
}));
rs.mock("@/components/workspace/flip-display", () => ({
  FlipDisplay: (props: Parameters<typeof StaticFlipDisplay>[0]) => (
    <StaticFlipDisplay {...props} />
  ),
}));
rs.mock("@/components/workspace/messages/markdown-content", () => ({
  MarkdownContent: ({ content }: { content: string }) => <div>{content}</div>,
}));
afterEach(cleanup);

it("updates a memoized reasoning header when only its duration changes", () => {
  const messages: Message[] = [
    {
      id: "reasoning",
      type: "ai",
      content: "",
      additional_kwargs: { reasoning_content: "Consider the question." },
    },
  ];
  const view = (durationSeconds: number) => (
    <I18nContext.Provider
      value={{ locale: "en-US", setLocale: () => undefined, t: enUS }}
    >
      <MessageGroup messages={messages} durationSeconds={durationSeconds} />
    </I18nContext.Provider>
  );
  const { rerender } = render(view(31));
  expect(
    screen.getByRole("button", { name: "Took 31s Reasoning" }),
  ).toBeTruthy();
  rerender(view(47));
  expect(
    screen.getByRole("button", { name: "Took 47s Reasoning" }),
  ).toBeTruthy();
  expect(
    screen.queryByRole("button", { name: "Took 31s Reasoning" }),
  ).toBeNull();
  expect(screen.getAllByTestId("run-duration")).toHaveLength(1);
});

it.each([false, true])(
  "hides the entire steps panel while preserving answer text (streaming=%s)",
  (isLoading) => {
    const messages: Message[] = [
      {
        id: "tool-call",
        type: "ai",
        content: "An answer fragment arrived with tool calls.",
        additional_kwargs: { reasoning_content: "I should inspect a file." },
        tool_calls: [
          {
            id: "file",
            name: "lookup",
            args: { description: "Inspecting the file" },
          },
          {
            id: "related",
            name: "lookup",
            args: { description: "Looking for related records" },
          },
        ],
      },
      {
        id: "failed-tool-result",
        type: "tool",
        tool_call_id: "related",
        content: "The lookup could not complete.",
        status: "error",
      },
      {
        id: "answer",
        type: "ai",
        content: "Here is the answer.",
        additional_kwargs: { reasoning_content: "I have the result." },
      },
    ];
    const draw = (showReasoning: boolean) => (
      <I18nContext.Provider
        value={{ locale: "en-US", setLocale: () => undefined, t: enUS }}
      >
        <AssistantReasoningVisibilityContext.Provider value={showReasoning}>
          <MessageGroup messages={messages} isLoading={isLoading} />
        </AssistantReasoningVisibilityContext.Provider>
      </I18nContext.Provider>
    );
    const { rerender } = render(draw(true));
    expect(screen.getByRole("button", { name: /Thinking/i })).toBeTruthy();
    expect(screen.getByText("Looking for related records")).toBeTruthy();
    expect(screen.getByText("Failed", { exact: true })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /more steps?/i }));
    expect(screen.getByText("Inspecting the file")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Less steps" })).toBeTruthy();

    rerender(draw(false));
    expect(screen.queryByRole("button", { name: /Thinking/i })).toBeNull();
    expect(
      screen.queryByRole("button", { name: /more steps?|less steps/i }),
    ).toBeNull();
    expect(screen.queryByText("I should inspect a file.")).toBeNull();
    expect(screen.queryByText("I have the result.")).toBeNull();
    expect(screen.queryByText("Inspecting the file")).toBeNull();
    expect(screen.queryByText("Looking for related records")).toBeNull();
    expect(screen.queryByText("Failed", { exact: true })).toBeNull();
    expect(screen.queryByText("The lookup could not complete.")).toBeNull();
    expect(
      screen.getByText("An answer fragment arrived with tool calls."),
    ).toBeTruthy();
    expect(screen.getByText("Here is the answer.")).toBeTruthy();
  },
);

it("preserves a clarification once with process details disabled", () => {
  const messages: Message[] = [
    {
      id: "clarify",
      type: "ai",
      content: "Which file should I open?",
      tool_calls: [{ id: "question", name: "ask_clarification", args: {} }],
    },
  ];

  render(
    <I18nContext.Provider
      value={{ locale: "en-US", setLocale: () => undefined, t: enUS }}
    >
      <AssistantReasoningVisibilityContext.Provider value={false}>
        <MessageGroup messages={messages} />
      </AssistantReasoningVisibilityContext.Provider>
    </I18nContext.Provider>,
  );

  expect(screen.getAllByText("Which file should I open?")).toHaveLength(1);
  expect(screen.queryByText(enUS.toolCalls.needYourHelp)).toBeNull();
});
