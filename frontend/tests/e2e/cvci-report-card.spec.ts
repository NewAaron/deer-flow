import { readFile } from "node:fs/promises";

import { expect, test } from "@playwright/test";

import { mockLangGraphAPI } from "./utils/mock-api";

for (const kind of ["pdf", "docx", "xlsx"]) {
  test(`an exported ${kind} receipt shows its thread-scoped download`, async ({
    page,
    context,
  }) => {
    const thread = "00000000-0000-4000-8000-000000004036";
    const filename = `CVCI报告-123456abcdef.${kind}`;
    const path = "/mnt/user-data/outputs/" + filename;
    const tool = "cvci_export_report";
    mockLangGraphAPI(page, {
      threads: [
        {
          thread_id: thread,
          title: "Report download",
          artifacts: [path],
          messages: [
            { type: "human", id: "report-question", content: `导出 ${kind}` },
            {
              type: "ai",
              id: "report-plan",
              content: "",
              tool_calls: [{ id: "report-call", name: tool, args: { kind } }],
            },
            {
              type: "tool",
              id: "report-receipt",
              name: tool,
              tool_call_id: "report-call",
              content: "报告已生成",
              additional_kwargs: { cvci_report_file: path },
            },
            { type: "ai", id: "report-answer", content: "可以下载报告。" },
          ],
        },
      ],
    });
    const original =
      kind === "pdf"
        ? await page.pdf()
        : Buffer.from(`receipt download: ${kind}`);
    const url = `/api/threads/${thread}/artifacts${path}`;
    await context.route(
      (requested) =>
        decodeURIComponent(requested.pathname) === url &&
        requested.search === "?download=true",
      (route) =>
        route.fulfill({
          contentType: "application/octet-stream",
          headers: {
            "Content-Disposition": `attachment; filename*=UTF-8''${encodeURIComponent(filename)}`,
          },
          body: original,
        }),
    );
    await page.goto(`/workspace/chats/${thread}`);
    const card = page.locator("[data-slot=card]").filter({ hasText: filename });
    const link = card.getByRole("link");
    await expect(link).toHaveCount(1, { timeout: 30000 });
    expect(decodeURIComponent((await link.getAttribute("href"))!)).toBe(
      url + "?download=true",
    );
    const delivered = page.waitForEvent("download");
    await link.click();
    const file = await delivered;
    expect(file.suggestedFilename()).toBe(filename);
    expect(await readFile(await file.path())).toEqual(original);
  });
}
