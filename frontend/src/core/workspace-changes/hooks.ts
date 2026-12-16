import { useQuery } from "@tanstack/react-query";

import { fetchWorkspaceChanges } from "./api";
import type { WorkspaceChangesResponse } from "./types";

const searchImagePath =
  /^(?:\/mnt\/user-data\/)?workspace\/public-images\/[a-f0-9]{32}\.jpg$/;

// Both views subtract only known image rows to preserve truncated business
// totals. The raw response stays in the query cache.
function visibleWorkspaceChanges(data: WorkspaceChangesResponse) {
  if (!data.available || !data.files.length) return data;
  const summary = { ...data.summary };
  const files = data.files.filter((file) => {
    if (
      file.symlink ||
      file.status === "symlink_created" ||
      !searchImagePath.test(file.path)
    ) {
      return true;
    }
    summary[file.status]--;
    summary.additions -= file.additions;
    summary.deletions -= file.deletions;
    return false;
  });
  return files.length === data.files.length
    ? data
    : { ...data, summary, files };
}

export function workspaceChangesQueryKey(
  threadId: string | undefined,
  runId: string | undefined,
  includeFiles: boolean,
  includeDiff: boolean,
) {
  return [
    "workspace-changes",
    threadId,
    runId,
    includeFiles,
    includeDiff,
  ] as const;
}

export function useWorkspaceChanges({
  threadId,
  runId,
  includeFiles = true,
  includeDiff = true,
  enabled = true,
}: {
  threadId?: string;
  runId?: string;
  includeFiles?: boolean;
  includeDiff?: boolean;
  enabled?: boolean;
}) {
  return useQuery<WorkspaceChangesResponse>({
    select: visibleWorkspaceChanges,
    queryKey: workspaceChangesQueryKey(
      threadId,
      runId,
      includeFiles,
      includeDiff,
    ),
    queryFn: () => {
      if (!threadId || !runId) {
        throw new Error("threadId and runId are required");
      }
      return fetchWorkspaceChanges({
        threadId,
        runId,
        includeFiles,
        includeDiff,
      });
    },
    enabled: enabled && Boolean(threadId) && Boolean(runId),
    retry: false,
    staleTime: 5 * 60 * 1000,
    refetchOnWindowFocus: false,
  });
}
