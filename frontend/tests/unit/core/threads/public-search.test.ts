import { expect, test } from "@rstest/core";

import {
  hasPublicSearchPermission,
  latestPublicSearchStatus,
  parsePublicSearchStatus,
  readPublicSearchHistory,
  type PublicSearchStatus,
} from "@/core/threads/public-search";

const searchStatus: PublicSearchStatus = {
  type: "public_search_status",
  run_id: "run-1",
  revision: 2,
  requested: true,
  authorized: true,
  phase: "searching",
  reason: null,
  provider: "cleversee",
  query_count: 1,
  attempt_count: 1,
  retry_count: 0,
  result_count: 0,
};

test("scopes permission by account and exact conversation identity", () => {
  const permission = { userId: "account-1", threadId: "draft-1" };
  expect(hasPublicSearchPermission(permission, "account-1", "draft-1")).toBe(
    true,
  );
  expect(hasPublicSearchPermission(permission, "account-1", "thread-2")).toBe(
    false,
  );
  expect(hasPublicSearchPermission(permission, "account-2", "draft-1")).toBe(
    false,
  );
  expect(hasPublicSearchPermission(null, undefined, "draft-1")).toBe(false);
});

test("rejects invalid run status fields", () => {
  expect(
    parsePublicSearchStatus({
      ...searchStatus,
      phase: "finished",
      reason: "matched",
      result_count: 0,
    })?.reason,
  ).toBe("no_match");
  expect(parsePublicSearchStatus(searchStatus)).toEqual(searchStatus);
  expect(parsePublicSearchStatus({ ...searchStatus, revision: -1 })).toBeNull();
  expect(
    parsePublicSearchStatus({ ...searchStatus, requested: "true" }),
  ).toBeNull();
  expect(
    parsePublicSearchStatus({ ...searchStatus, phase: "unknown" }),
  ).toBeNull();
});

test("keeps image counts independent from web results and accepts legacy events", () => {
  const status = { ...searchStatus, image_status: "matched", image_count: 2 };
  expect(parsePublicSearchStatus(status)).toEqual(status);
  expect(parsePublicSearchStatus({ ...status, image_count: -1 })).toEqual(
    searchStatus,
  );
  expect(
    parsePublicSearchStatus({ ...status, image_status: "unknown" }),
  ).toEqual(searchStatus);
});

test("restores the latest revision from mixed history and ignores stale replay", () => {
  const finished: PublicSearchStatus = {
    ...searchStatus,
    revision: 4,
    phase: "finished",
    reason: "matched",
    result_count: 3,
  };
  const rows = [
    { event_type: "run.public_search", content: JSON.stringify(finished) },
    { event_type: "run.public_search", content: searchStatus },
    {
      event_type: "run.public_search",
      content: { ...finished, run_id: "run-2", revision: 5 },
    },
    { event_type: "run.public_search", content: "{invalid" },
    { event_type: "run.end", content: { ...finished, revision: 6 } },
  ];
  expect(readPublicSearchHistory(rows, "run-1")).toEqual(finished);
  expect(readPublicSearchHistory([], "run-1")).toBeNull();
  expect(latestPublicSearchStatus(finished, searchStatus)).toBe(finished);
});
