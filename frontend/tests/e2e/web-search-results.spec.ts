import { expect, test } from "@playwright/test";

import {
  MOCK_RUN_ID,
  MOCK_THREAD_ID,
  mockLangGraphAPI,
  runStreamThreadId,
} from "./utils/mock-api";

test("web search is opt-in and resets when the chat reloads", async ({
  page,
}) => {
  mockLangGraphAPI(page, {
    threads: [{ thread_id: MOCK_THREAD_ID, title: "Search permissions" }],
  });
  await page.route("**/api/features", (route) =>
    route.fulfill({ json: { web_search: { available: true } } }),
  );
  const searchPermissions: unknown[] = [];
  await page.route("**/runs/stream", (route) => {
    const body = route.request().postDataJSON() as {
      context?: { allow_web_search?: unknown };
    };
    searchPermissions.push(body.context?.allow_web_search);
    return route.fallback();
  });

  await page.goto(`/workspace/chats/${MOCK_THREAD_ID}`);
  const toggle = page.getByRole("button", {
    name: "Allow web search",
    exact: true,
  });
  const input = page.locator("textarea");
  await expect(toggle).toHaveAttribute("aria-pressed", "false");
  await input.fill("Check the latest public information");
  await input.press("Enter");
  await expect.poll(() => searchPermissions).toEqual([undefined]);

  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-pressed", "true");
  await input.fill("Check again with permission");
  await input.press("Enter");
  await expect.poll(() => searchPermissions).toEqual([undefined, true]);
  await expect(toggle).toHaveAttribute("aria-pressed", "true");

  await page.reload();
  await expect(toggle).toHaveAttribute("aria-pressed", "false");
});

test("a web search grant on a draft does not carry into a saved chat", async ({
  page,
}) => {
  mockLangGraphAPI(page, {
    threads: [{ thread_id: MOCK_THREAD_ID, title: "Saved conversation" }],
  });
  await page.route("**/api/features", (route) =>
    route.fulfill({ json: { web_search: { available: true } } }),
  );

  await page.goto("/workspace/chats/new");
  const toggle = page.getByRole("button", {
    name: "Allow web search",
    exact: true,
  });
  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-pressed", "true");
  await page
    .locator("[data-sidebar='sidebar']")
    .locator(`a[href="/workspace/chats/${MOCK_THREAD_ID}"]`)
    .click();
  await expect(page).toHaveURL(`/workspace/chats/${MOCK_THREAD_ID}`);
  await expect(toggle).toHaveAttribute("aria-pressed", "false");
});

test("saving the same draft keeps its web search grant", async ({ page }) => {
  mockLangGraphAPI(page, { honorRequestedThreadId: true });
  await page.route("**/api/features", (route) =>
    route.fulfill({ json: { web_search: { available: true } } }),
  );
  await page.route("**/runs/stream", (route) =>
    route.fulfill({
      headers: {
        "Content-Type": "text/event-stream",
        "Content-Location": `/threads/${runStreamThreadId(route)}/runs/${MOCK_RUN_ID}`,
      },
      body: "event: end\ndata: {}\n\n",
    }),
  );

  await page.goto("/workspace/chats/new");
  const toggle = page.getByRole("button", {
    name: "Allow web search",
    exact: true,
  });
  await toggle.click();
  const input = page.locator("textarea");
  await input.fill("Check the latest public information");
  await input.press("Enter");

  await expect(page).toHaveURL(/\/workspace\/chats\/[0-9a-f-]{36}$/i);
  await expect(toggle).toHaveAttribute("aria-pressed", "true");
});

test("each answer restores its own recorded search status after reload", async ({
  page,
}) => {
  const recordedRunId = "run-recorded-search";
  const oldRunId = "run-old-search";
  const threadId = MOCK_THREAD_ID;
  mockLangGraphAPI(page, {
    threads: [
      {
        thread_id: threadId,
        title: "Search history",
        messages: [
          {
            type: "human",
            id: "q1",
            content: "Old question",
            run_id: oldRunId,
          },
          { type: "ai", id: "a1", content: "Old answer", run_id: oldRunId },
          {
            type: "human",
            id: "q2",
            content: "Public news",
            run_id: recordedRunId,
          },
          {
            type: "ai",
            id: "a2",
            content: "Published result",
            run_id: recordedRunId,
          },
        ],
      },
    ],
  });
  await page.route("**/api/features", (route) =>
    route.fulfill({ json: { web_search: { available: true } } }),
  );

  const content = {
    type: "public_search_status",
    run_id: recordedRunId,
    revision: 3,
    requested: true,
    authorized: true,
    phase: "finished",
    reason: "matched",
    provider: "cleversee",
    query_count: 1,
    attempt_count: 1,
    retry_count: 0,
    result_count: 2,
  };
  await page.route(
    /\/runs\/[^/]+\/events\?event_types=run.public_search$/,
    (route) =>
      route.fulfill({
        json: route.request().url().includes(`/runs/${recordedRunId}/`)
          ? [
              {
                event_type: "run.public_search",
                content: JSON.stringify(content),
              },
              {
                event_type: "run.public_search",
                content: {
                  ...content,
                  revision: 1,
                  phase: "searching",
                  reason: null,
                },
              },
            ]
          : [],
      }),
  );

  await page.goto(`/workspace/chats/${threadId}`);
  const status = page.locator(
    `[data-testid="public-search-status"][data-run-id="${recordedRunId}"]`,
  );
  const oldStatus = page.locator(
    `[data-testid="public-search-status"][data-run-id="${oldRunId}"]`,
  );
  await expect(status).toHaveCount(1);
  await expect(status).toContainText("Sources were found");
  await expect(status).toContainText("Results 2");
  await expect(oldStatus).toContainText("Not recorded");
  await page.reload();
  await expect(status).toContainText("Sources were found");
});

for (const shape of ["array", "webz", "webz-malformed"] as const) {
  test(`search source links from ${shape} results survive reload`, async ({
    page,
  }) => {
    const threadId = "00000000-0000-0000-0000-000000005880";
    const results: unknown[] = [
      {
        title: "Renewable energy news",
        url: "https://example.com/news",
        content: "Matching passage",
        published_at: "2026-09-20T12:00:00Z",
        source: { domain: "example.com", language: "english", country: "US" },
      },
    ];
    if (shape === "webz-malformed") {
      results.unshift(null, {
        title: { text: "Invalid title" },
        url: "https://example.com/invalid",
      });
      results.push({ title: "Invalid URL", url: 42 });
    }
    const payload =
      shape === "array"
        ? results
        : {
            query: "renewable energy",
            returned_results: results.length,
            results,
          };
    mockLangGraphAPI(page, {
      threads: [
        {
          thread_id: threadId,
          title: "News research",
          messages: [
            { type: "human", id: "human", content: "Find recent energy news" },
            {
              type: "ai",
              id: "ai-search",
              content: "",
              tool_calls: [
                {
                  id: "search-5880",
                  name: "web_search",
                  args: { query: "renewable energy" },
                },
              ],
            },
            {
              type: "tool",
              id: "search-result",
              tool_call_id: "search-5880",
              name: "web_search",
              content: JSON.stringify(payload),
            },
            {
              type: "ai",
              id: "answer",
              content: "The news search is complete.",
            },
          ],
        },
      ],
    });
    await page.goto(`/workspace/chats/${threadId}`);
    const link = page.getByRole("link", {
      name: "Renewable energy news",
      exact: true,
    });
    await expect(link).toBeVisible();
    await expect(link).toHaveAttribute("href", "https://example.com/news");
    await expect(link).toHaveAttribute("rel", "noopener noreferrer");
    await page.reload();
    await expect(link).toBeVisible();
    await expect(link).toHaveAttribute("href", "https://example.com/news");
  });
}
