import type { Message } from "@langchain/langgraph-sdk";
import { expect, it } from "@rstest/core";

import {
  CVCI_PASSAGE_IMAGES_TOOL,
  readCvciPassageImages,
  type CvciPassageImages,
} from "@/core/cvci-passage-images/tool-result";
import { getMessageGroups } from "@/core/messages/utils";

const passage = {
  version: 1,
  cardId: "9d574ceb-c042-46df-9863-5a47060ef1f9",
  checkpointName: null,
  occurredAt: "2026-10-08T08:00:00+08:00",
  images: [{ imageType: "OVERVIEW", storageType: "LOCAL" }],
} satisfies CvciPassageImages;

it("renders replayed passage results once and ignores the marker on other tools", () => {
  const result = {
    type: "tool",
    id: "passage-result",
    name: CVCI_PASSAGE_IMAGES_TOOL,
    tool_call_id: "passage-call",
    content: "Passage image available.",
    additional_kwargs: { cvci_passage_images: passage },
  } satisfies Message;
  const other = { ...result, name: "read_file" };
  expect(readCvciPassageImages(other)).toBeNull();
  expect(readCvciPassageImages(result)).toEqual(passage);

  const invocation = {
    type: "ai",
    id: "invocation",
    content: "",
    tool_calls: [{ id: "passage-call", name: result.name, args: {} }],
  } satisfies Message;
  const groups = getMessageGroups([invocation, result, { ...result }]);
  expect(groups.map(({ type }) => type)).toEqual([
    "assistant:processing",
    "assistant:cvci-passage-images",
  ]);
  expect(groups[1]).toMatchObject({ passage, messages: [result] });
});
