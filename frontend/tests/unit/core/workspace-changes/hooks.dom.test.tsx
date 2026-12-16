import { afterEach, expect, test } from "@rstest/core";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, renderHook } from "@testing-library/react";

import {
  useWorkspaceChanges,
  workspaceChangesQueryKey,
} from "@/core/workspace-changes/hooks";
import { getChangedFileCount } from "@/core/workspace-changes/summary";

afterEach(cleanup);

const folder = "/mnt/user-data/workspace/public-images/";
const id = "0123456789abcdef0123456789abcdef";
const picture = folder + id + ".jpg";

function readChanges(paths: string[], includeDiff: boolean) {
  const client = new QueryClient();
  const key = workspaceChangesQueryKey("thread", "run", true, includeDiff);
  const raw = {
    available: true,
    summary: {
      created: paths.length,
      modified: 0,
      deleted: 0,
      symlink_created: 0,
      additions: 0,
      deletions: 0,
      truncated: false,
    },
    files: paths.map((path) => ({
      root: "workspace",
      path,
      status: "created",
      additions: 0,
      deletions: 0,
    })),
  };
  client.setQueryData(key, raw);
  const { result, unmount } = renderHook(
    () =>
      useWorkspaceChanges({
        threadId: "thread",
        runId: "run",
        includeDiff,
        enabled: false,
      }),
    {
      wrapper: ({ children }) => (
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      ),
    },
  );
  try {
    expect(client.getQueryData(key)).toBe(raw);
    expect(raw.files).toHaveLength(paths.length);
    expect(raw.summary.created).toBe(paths.length);
    return result.current.data!;
  } finally {
    unmount();
    client.clear();
  }
}

test("an image-only run has no edited-file badge", () => {
  const changes = readChanges(
    [
      picture,
      folder + "a".repeat(32) + ".jpg",
      folder + "b".repeat(32) + ".jpg",
    ],
    false,
  );
  expect(getChangedFileCount(changes.summary)).toBe(0);
  expect(changes.files).toEqual([]);
});

test.each([true, false])(
  "the badge and diff panel preserve business files (includeDiff=%s)",
  (includeDiff) => {
    const expected = [
      "/mnt/user-data/workspace/notes.txt",
      "/mnt/user-data/outputs/public-images/" + id + ".jpg",
      folder + "docs/" + id + ".jpg",
      folder + id.toUpperCase() + ".jpg",
      folder + id + ".JPG",
      folder + id.slice(1) + ".jpg",
      folder + id + ".png",
      folder + "photo.jpg",
    ];
    const changes = readChanges([picture, ...expected], includeDiff);
    expect(getChangedFileCount(changes.summary)).toBe(expected.length);
    expect(changes.files.map((file) => file.path)).toEqual(expected);
  },
);
