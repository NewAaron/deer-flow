import { afterEach, expect, it, rs } from "@rstest/core";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { useContext } from "react";

import { fetchAssistantReasoningVisible } from "@/core/features/api";
import {
  AssistantDisplayBoundary,
  AssistantReasoningVisibilityContext,
} from "@/core/features/assistant-display";

rs.mock("@/core/features/api", () => ({
  fetchAssistantReasoningVisible: rs.fn(),
}));
const fetchReasoningVisibility = rs.mocked(fetchAssistantReasoningVisible);

function Reasoning() {
  return useContext(AssistantReasoningVisibilityContext) ? "Reasoning" : null;
}

function renderAssistant(cvciDeployment: boolean) {
  const client = new QueryClient();
  const view = render(
    <QueryClientProvider client={client}>
      <AssistantDisplayBoundary cvciDeployment={cvciDeployment}>
        <Reasoning />
      </AssistantDisplayBoundary>
    </QueryClientProvider>,
  );
  return { ...view, client };
}

afterEach(() => {
  cleanup();
  fetchReasoningVisibility.mockReset();
});

it("keeps reasoning visible on deployments outside CVCI without a configuration read", () => {
  renderAssistant(false);
  expect(screen.getByText("Reasoning")).toBeTruthy();
  expect(fetchReasoningVisibility).not.toHaveBeenCalled();
});

it("waits for confirmation and hides reasoning when the next read fails", async () => {
  let enableReasoning!: (visible: boolean) => void;
  fetchReasoningVisibility.mockImplementationOnce(
    () => new Promise((resolve) => (enableReasoning = resolve)),
  );
  const { client } = renderAssistant(true);
  expect(screen.queryByText("Reasoning")).toBeNull();
  enableReasoning(true);
  expect(await screen.findByText("Reasoning")).toBeTruthy();

  fetchReasoningVisibility.mockRejectedValueOnce(new Error("Unavailable"));
  await client.invalidateQueries({
    queryKey: ["features", "assistant_display"],
  });
  await waitFor(() => expect(screen.queryByText("Reasoning")).toBeNull());
});
