import type { Message } from "@langchain/langgraph-sdk";
import { describe, expect, it } from "@rstest/core";

import {
  CVCI_PERMIT_ORIGINAL_TOOL,
  readCvciPermitOriginal,
  type CvciPermitOriginal,
} from "@/core/cvci-permit-original/tool-result";
import { getMessageGroups } from "@/core/messages/utils";

const original = {
  version: 1,
  documentId: "9d574ceb-c042-46df-9863-5a47060ef1f9",
  permitKind: "TRANSPORT",
  permitCode: "TEST-01",
  filename: "清运核准原件.pdf",
  mediaType: "application/pdf",
  sizeBytes: 1272,
} satisfies CvciPermitOriginal;

const result = {
  type: "tool",
  id: "original-result",
  name: CVCI_PERMIT_ORIGINAL_TOOL,
  tool_call_id: "original-call",
  content: "Original available.",
  additional_kwargs: { cvci_permit_original: original },
} satisfies Message;

describe("CVCI permit original tool result", () => {
  it("accepts the versioned marker on the correct tool only", () => {
    expect(readCvciPermitOriginal(result)).toEqual(original);
    expect(
      readCvciPermitOriginal({ ...result, name: "write_file" }),
    ).toBeNull();
    expect(
      readCvciPermitOriginal({ ...result, additional_kwargs: {} }),
    ).toBeNull();
    for (const invalid of [
      { version: 2 },
      { documentId: "../other" },
      { permitKind: "VEHICLE" },
      { filename: "test/permit.pdf" },
      { mediaType: "text/html" },
      { sizeBytes: 21 * 1024 * 1024 },
    ]) {
      expect(
        readCvciPermitOriginal({
          ...result,
          additional_kwargs: {
            cvci_permit_original: { ...original, ...invalid },
          },
        }),
      ).toBeNull();
    }
  });

  it("renders a replayed document once and keeps sibling results in the tool steps", () => {
    const invocation = {
      type: "ai",
      id: "invocation",
      content: "",
      tool_calls: [
        { id: "original-call", name: result.name, args: {} },
        { id: "sibling-call", name: "read_file", args: {} },
      ],
    } satisfies Message;
    const sibling = {
      type: "tool",
      id: "sibling",
      name: "read_file",
      tool_call_id: "sibling-call",
      content: "Done",
    } satisfies Message;
    const groups = getMessageGroups([
      invocation,
      result,
      { ...result },
      sibling,
    ]);
    expect(groups.map(({ type }) => type)).toEqual([
      "assistant:processing",
      "assistant:cvci-permit-original",
    ]);
    expect(groups[0]?.messages).toEqual([invocation, result, sibling]);
    expect(groups[1]).toMatchObject({ original, messages: [result] });
  });
});
