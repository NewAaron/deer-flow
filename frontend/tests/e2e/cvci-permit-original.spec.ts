import { readFile } from "node:fs/promises";

import { expect, test } from "@playwright/test";

import { mockLangGraphAPI } from "./utils/mock-api";

const threadId = "00000000-0000-0000-0000-000000003130";
const documentId = "9d574ceb-c042-46df-9863-5a47060ef1f9";
const toolName = "cvci_get_permit_original";
const png = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aAvsAAAAASUVORK5CYII=",
  "base64",
);

test("previews and downloads the original permit from chat on a narrow screen", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 812 });
  const filename = "处置核准原件.png";
  const original = {
    version: 1,
    documentId,
    permitKind: "DISPOSAL",
    permitCode: "TEST-002",
    filename,
    mediaType: "image/png",
    sizeBytes: png.length,
  };
  mockLangGraphAPI(page, {
    threads: [
      {
        thread_id: threadId,
        title: "Original permit",
        messages: [
          {
            type: "human",
            id: "permit-user",
            content: "Show the original disposal permit.",
          },
          {
            type: "ai",
            id: "permit-tool",
            content: "",
            tool_calls: [{ id: "permit-call", name: toolName, args: {} }],
          },
          {
            type: "tool",
            id: "permit-result",
            name: toolName,
            tool_call_id: "permit-call",
            content: "Original available.",
            additional_kwargs: { cvci_permit_original: original },
          },
          {
            type: "ai",
            id: "permit-answer",
            content: "The original is ready to preview.",
          },
        ],
      },
    ],
  });
  const resourcePath = `/api/threads/${threadId}/permit-originals/${documentId}`;
  let replaced = false;
  await page.route(`**${resourcePath}*`, async (route) => {
    if (replaced) {
      await route.fulfill({
        status: 409,
        json: { detail: { code: "cvci_permit_original_changed" } },
      });
    } else {
      await route.fulfill({ contentType: original.mediaType, body: png });
    }
  });

  await page.goto(`/workspace/chats/${threadId}`);
  const card = page.getByRole("region", { name: "Original disposal permit" });
  await expect(card).toHaveCount(1);
  await expect(card.getByText(/TEST-002.*处置核准原件\.png/)).toBeVisible();
  await card.getByRole("button", { name: "Preview original" }).click();
  const image = card.getByRole("img", { name: filename });
  await expect(image).toHaveJSProperty("naturalWidth", 1);
  expect((await card.boundingBox())!.width).toBeLessThanOrEqual(390);

  const downloadRequest = page.waitForRequest((request) => {
    const url = new URL(request.url());
    return (
      url.pathname === resourcePath &&
      url.searchParams.get("download") === "true"
    );
  });
  const saved = page.waitForEvent("download");
  await card.getByRole("button", { name: "Download original" }).click();
  await downloadRequest;
  const download = await saved;
  expect(download.suggestedFilename()).toBe(filename);
  expect(await readFile(await download.path())).toEqual(png);

  replaced = true;
  await page.reload();
  await card.getByRole("button", { name: "Preview original" }).click();
  await expect(card.getByRole("status")).toHaveText(
    /This original has been replaced/,
  );
  await expect(
    card.getByRole("button", { name: "Download original" }),
  ).toBeDisabled();
  await expect(image).toHaveCount(0);
});
