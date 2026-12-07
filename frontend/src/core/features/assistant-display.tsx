"use client";

import { useQuery } from "@tanstack/react-query";
import { createContext, type ReactNode } from "react";

import { fetchAssistantReasoningVisible } from "./api";

export const AssistantReasoningVisibilityContext = createContext(true);

export function AssistantDisplayBoundary({
  children,
  cvciDeployment,
}: {
  children: ReactNode;
  cvciDeployment: boolean;
}) {
  const { data, isSuccess } = useQuery({
    queryKey: ["features", "assistant_display"],
    queryFn: ({ signal }) => fetchAssistantReasoningVisible(signal),
    enabled: cvciDeployment,
    retry: false,
  });
  // In CVCI, show reasoning only after the Gateway confirms it is enabled.
  const visible = !cvciDeployment || (isSuccess && data === true);

  return (
    <AssistantReasoningVisibilityContext.Provider value={visible}>
      {children}
    </AssistantReasoningVisibilityContext.Provider>
  );
}
