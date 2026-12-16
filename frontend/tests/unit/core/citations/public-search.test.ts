import type { Message } from "@langchain/langgraph-sdk";
import { expect, test } from "@rstest/core";

import { publicSearchEvidenceByMessage } from "@/core/citations/public-search";
import { extractCitationSources } from "@/core/citations/sources";

const source = "https://example.com/lot";
const path =
  "/mnt/user-data/workspace/public-images/0123456789abcdef0123456789abcdef.jpg";
const image = { path, source_url: source, title: "Auction lot" };
const payload = {
  run_id: "r1",
  status: "matched",
  results: [{ title: "Lot", url: source }],
  image_status: "matched",
  images: [image],
};
const tool = {
  type: "tool",
  id: "tool",
  name: "web_search",
  tool_call_id: "call1",
  content: JSON.stringify(payload),
} as const;
const answer = { type: "ai", id: "answer", content: "Auction" } as const;

test("only unavailable images can provide up to three valid source pages separate from web citations", () => {
  const pages = [
    null,
    { title: "Unsafe", source_url: "javascript:alert(1)" },
    { title: "Missing schema", source_url: "//example.com/incomplete" },
    { title: "Bad", source_url: "https://example.org@wrong.example.com" },
    { title: "", source_url: "https://example.com/empty" },
    { title: "Page 1", source_url: "https://example.com/a" },
    { title: "Duplicate", source_url: "https://example.com/a" },
    { title: "Page 2", source_url: "http://example.com/b" },
    { title: "Page 3", source_url: "https://example.com/c" },
    { title: "Page 4", source_url: "https://example.com/d" },
  ];
  const read = (image_status: string) =>
    publicSearchEvidenceByMessage([
      {
        ...tool,
        content: JSON.stringify({
          ...payload,
          image_status,
          image_sources: pages,
        }),
      },
      answer,
    ]).get("answer")!;
  const unavailable = read("unavailable");
  expect(unavailable.images).toEqual([]);
  expect(unavailable.imageSources.map((page) => page.title)).toEqual([
    "Page 1",
    "Page 2",
    "Page 3",
  ]);
  expect([...unavailable.urls]).toEqual([source]);
  expect(unavailable.imageOwner).toBe("answer");
  for (const status of [
    "matched",
    "no_match",
    "not_requested",
    "original_unverified",
  ]) {
    expect(read(status).imageSources).toEqual([]);
  }
});

test("links only returned web citations and limits images to the final answer in this turn", () => {
  const rows: Message[] = [
    tool,
    { ...answer, id: "first" },
    answer,
    { type: "human", id: "next", content: "New question" },
    { ...answer, id: "last" },
  ];
  const evidence = publicSearchEvidenceByMessage(rows);
  const result = evidence.get("answer");
  expect(result?.images).toEqual([{ path, source, title: image.title }]);
  expect(result?.imageOwner).toBe("answer");
  expect(evidence.get("first")?.imageOwner).toBe("answer");
  expect(evidence.has("last")).toBe(false);
  expect(
    extractCitationSources(
      "[citation:Lot](https://example.com/lot) [citation:Wrong](https://example.com/other) [ordinary](https://example.com/extra)",
      [],
      result?.urls,
    ).map((entry) => entry.url),
  ).toEqual([source]);
});

test("does not reuse evidence from a different run, a failed tool or a model-generated message", () => {
  const next = { ...answer, run_id: "r2" };
  const wrong = { ...tool, run_id: "r2" };
  for (const rows of [
    [tool, next],
    [wrong, answer],
    [{ ...tool, type: "ai" }, answer],
    [{ ...tool, status: "error" }, answer],
    [{ ...tool, content: "{" }, answer],
  ] as Message[][]) {
    expect(publicSearchEvidenceByMessage(rows).has("answer")).toBe(false);
  }
});

test("web and image evidence have independent statuses and validate paths and source URLs", () => {
  const read = (overrides: Record<string, unknown>) =>
    publicSearchEvidenceByMessage([
      { ...tool, content: JSON.stringify({ ...payload, ...overrides }) },
      answer,
    ]).get("answer")!;
  const result = read({
    status: "no_match",
    images: [
      null,
      { ...image, path: "https://example.com/fake.jpg" },
      { ...image, path: path.replace("public-images", "public-images/..") },
      {
        ...image,
        path: path.replace("0123", "1123"),
        source_url: "javascript:alert(1)",
      },
      image,
      image,
    ],
  });
  expect(result.urls.size).toBe(0);
  expect(result.images).toHaveLength(1);
  expect(
    extractCitationSources(
      "[citation:Lot](https://example.com/lot)",
      [],
      result.urls,
    ),
  ).toEqual([]);
  const unavailable = read({ image_status: "original_unverified" });
  expect(unavailable.images).toEqual([]);
  expect(unavailable.urls.has(source)).toBe(true);
});
