import { expect, test } from "@rstest/core";

import {
  parsePayload,
  parseSession,
  playbackURL,
} from "../../../../../backend/extensions/sources/deerflow-extension-cvci-passage-video/deerflow_extension_cvci_passage_video/static/model.mjs";

const item = {
  cardId: "00000000-0000-4000-8000-000000000002",
  passageId: "9223372036854775807",
  occurredAt: "2026-12-11T04:00:00Z",
  plate: "测试车牌",
  sourcePlaceName: "测试地点",
};
const payload = {
  kind: "list",
  items: [item],
  total: 1,
  pageNo: 1,
  pageSize: 20,
  hasMore: false,
  from: "2026-12-10T16:00:00Z",
  until: "2026-12-11T16:00:00Z",
};
const session = {
  passageId: item.passageId,
  captureTime: item.occurredAt,
  startTime: "2026-12-11T03:59:40Z",
  endTime: "2026-12-11T04:00:20Z",
  expiresAt: "2099-12-11T04:00:00Z",
  segments: [
    {
      playbackUrl: "http://media.example/a.m3u8?token=synthetic",
      startTime: "2026-12-11T03:59:40Z",
      endTime: "2026-12-11T03:59:50Z",
      durationSeconds: 10,
    },
    {
      playbackUrl: "http://media.example/b.m3u8?token=synthetic",
      startTime: "2026-12-11T04:00:00Z",
      endTime: "2026-12-11T04:00:20Z",
      durationSeconds: 20,
    },
  ],
  missingRanges: [
    { startTime: "2026-12-11T03:59:50Z", endTime: "2026-12-11T04:00:00Z" },
  ],
};

test("passage metadata preserves string IDs and rejects extra URL or invalid time fields", () => {
  expect(parsePayload(payload)).toEqual(payload);
  for (const invalid of [
    { ...payload, playbackUrl: "https://media.example/a.m3u8" },
    { ...payload, items: [{ ...item, passageId: 123 }] },
    { ...payload, items: [{ ...item, occurredAt: "2026-12-11T12:00:00" }] },
    { ...payload, items: [{ ...item, token: "synthetic" }] },
    { ...payload, items: [item, item] },
  ])
    expect(() => parsePayload(invalid)).toThrow();
});

test("signed HLS URLs allow token queries but reject credentials, fragments and mixed content", () => {
  const valid = "http://media.example/a.m3u8?token=synthetic%3Avalue";
  expect(playbackURL(valid, "http:")).toBe(valid);
  for (const value of [
    "javascript:alert(1)",
    "https://user:secret@media.example/a.m3u8",
    "https://media.example/a.m3u8#secret",
    "https://media.example/a.m3u8?other=secret",
    "https://media.example/a.m3u8?token=a&token=b",
  ])
    expect(() => playbackURL(value, "http:")).toThrow();
  expect(() => playbackURL(valid, "https:")).toThrow();
});

test("sessions retain ordered partial recordings and reject stale or mismatched responses", () => {
  expect(parseSession(session, item.passageId, "http:").segments).toHaveLength(
    2,
  );
  expect(
    parseSession({ ...session, segments: [] }, item.passageId, "http:")
      .segments,
  ).toHaveLength(0);
  for (const invalid of [
    { ...session, passageId: "1" },
    { ...session, expiresAt: "2000-01-01T00:00:00Z" },
    { ...session, segments: [...session.segments].reverse() },
    { ...session, startTime: "2026-12-11T11:59:40" },
    {
      ...session,
      segments: [{ ...session.segments[0], endTime: "2026-12-11T04:01:00Z" }],
    },
  ])
    expect(() => parseSession(invalid, item.passageId, "http:")).toThrow();
});
