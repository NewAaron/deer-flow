import { readFile } from "node:fs/promises";
import path from "node:path";

import { expect, test, type Locator } from "@playwright/test";

import { mockLangGraphAPI } from "./utils/mock-api";

const threadId = "00000000-0000-4000-8000-000000004026";
const cardId = "00000000-0000-4000-8000-000000004027";
const deviceId = "00000000-0000-4000-8000-000000004028";
const tool = "cvci_preview_device_video";
test.use({ channel: "chromium" });

async function paintedFrame(video: Locator) {
  return video.evaluate(
    (el: HTMLVideoElement) =>
      new Promise<number>((resolve) => {
        el.requestVideoFrameCallback((_, metadata) =>
          resolve(metadata.mediaTime),
        );
      }),
  );
}

test("a live camera card decodes frames, pauses and reconnects to the live edge", async ({
  page,
}) => {
  test.setTimeout(120_000);
  mockLangGraphAPI(page, {
    threads: [
      {
        thread_id: threadId,
        title: "Synthetic live camera",
        messages: [
          { type: "human", id: "video-question", content: "显示设备实时监控" },
          {
            type: "ai",
            id: "video-request",
            content: "",
            tool_calls: [{ id: "preview-camera", name: tool, args: {} }],
          },
          {
            type: "tool",
            id: "video-receipt",
            name: tool,
            tool_call_id: "preview-camera",
            content: "通道已就绪",
            additional_kwargs: {
              cvci_device_video: {
                version: 1,
                deviceId,
                cardId,
                channels: ["north", "south"],
              },
            },
          },
          { type: "ai", id: "video-answer", content: "可选择通道并播放。" },
        ],
      },
    ],
  });
  // One second of FFmpeg's synthetic test pattern (H.264 baseline, 10 fps,
  // track timescale 10000). Shift each fragment's decode time and advance
  // the playlist in wall-clock time, producing a live stream with no ENDLIST.
  const pattern = await readFile(
    path.join(process.cwd(), "tests/e2e/fixtures/cvci-live-pattern.mp4"),
  );
  const moof = pattern.indexOf("moof") - 4;
  const mediaEnd = pattern.indexOf("mfra") - 4;
  expect(moof).toBeGreaterThan(0);
  expect(mediaEnd).toBeGreaterThan(moof);
  const fragment = pattern.subarray(moof, mediaEnd);
  const tfdt = fragment.indexOf("tfdt");
  const mfhd = fragment.indexOf("mfhd");
  expect(fragment[tfdt + 4]).toBe(1);
  let start = 0;
  let granted = true;
  let blockScriptRead = false;
  let blockedScriptRequests = 0;
  let directFile = false;
  let tickets = 0;
  const sequences = new Map<number, number[]>();
  await page.route(
    `**/api/threads/${threadId}/device-videos/${cardId}/*`,
    (route) => {
      expect(route.request().method()).toBe("POST");
      if (!granted)
        return route.fulfill({
          status: 403,
          json: { detail: "当前账号无权播放此通道" },
        });
      if (!start) start = Date.now();
      const origin = new URL(route.request().url()).origin;
      // Exercise signed ICC playback and reconnect, then the legacy fallback paths.
      const icc = tickets < 2;
      return route.fulfill({
        json: {
          ...(icc ? { sourceType: "ICC" } : {}),
          playbackUrl: `${origin}/cvci-test-live/${++tickets}/${directFile ? "clip.mp4" : "index.m3u8"}${icc ? "?token=test%3Asession" : ""}`,
        },
      });
    },
  );
  await page.route("**/cvci-test-live/**", (route) => {
    const source = new URL(route.request().url());
    const [, ticket, file] = /\/cvci-test-live\/(\d+)\/([^/]+)$/.exec(
      source.pathname,
    )!;
    if (file === "index.m3u8" && Number(ticket) <= 2)
      expect(source.searchParams.get("token")).toBe("test:session");
    if (file === "clip.mp4")
      return route.fulfill({ contentType: "video/mp4", body: pattern });
    if (file === "index.m3u8") {
      if (
        blockScriptRead &&
        ["fetch", "xhr"].includes(route.request().resourceType())
      ) {
        blockedScriptRequests++;
        return route.fulfill({ status: 403 });
      }
      const sequence = Math.floor((Date.now() - start) / 1000);
      const playlist = [
        "#EXTM3U",
        "#EXT-X-VERSION:7",
        "#EXT-X-TARGETDURATION:1",
        `#EXT-X-MEDIA-SEQUENCE:${sequence}`,
        '#EXT-X-MAP:URI="init.mp4"',
      ];
      for (let i = sequence; i < sequence + 6; i++)
        playlist.push("#EXTINF:1.0,", i + ".m4s");
      return route.fulfill({
        contentType: "application/vnd.apple.mpegurl",
        body: playlist.join("\n") + "\n",
      });
    }
    if (file === "init.mp4")
      return route.fulfill({
        contentType: "video/mp4",
        body: pattern.subarray(0, moof),
      });
    const index = Number.parseInt(file!, 10);
    const bytes = Buffer.from(fragment);
    bytes.writeUInt32BE(index + 1, mfhd + 8);
    bytes.writeBigUInt64BE(BigInt(index * 10000), tfdt + 8);
    const fetched = sequences.get(Number(ticket)) ?? [];
    fetched.push(index);
    sequences.set(Number(ticket), fetched);
    return route.fulfill({ contentType: "video/mp4", body: bytes });
  });
  await page.goto(`/workspace/chats/${threadId}`);
  const card = page.getByRole("region", { name: "设备实时监控" });
  const play = card.getByRole("button", { name: "播放", exact: true });
  const video = card.locator("video");
  await expect(play).toBeVisible({ timeout: 60000 });
  expect(tickets).toBe(0);
  await play.click();
  await expect(card.getByRole("button", { name: "暂停" })).toBeVisible({
    timeout: 20000,
  });
  const first = await paintedFrame(video);
  expect(await paintedFrame(video)).toBeGreaterThan(first);
  expect(
    await video.evaluate((el: HTMLVideoElement) =>
      el.currentSrc.startsWith("blob:"),
    ),
  ).toBe(true);
  await card.getByRole("button", { name: "暂停" }).click();
  await expect(video).toHaveJSProperty("paused", true);
  const stopped = await video.evaluate(
    (el: HTMLVideoElement) => el.currentTime,
  );
  const before = Math.max(...sequences.get(1)!);
  // Wait long enough for the live window to move past every pre-pause fragment.
  await expect
    .poll(() => Math.floor((Date.now() - start) / 1000), { timeout: 15000 })
    .toBeGreaterThan(before);
  expect(
    await video.evaluate((el: HTMLVideoElement) => el.currentTime),
  ).toBeCloseTo(stopped, 1);
  await card.getByRole("button", { name: "继续播放" }).click();
  await expect(card.getByRole("button", { name: "暂停" })).toBeVisible({
    timeout: 20000,
  });
  const resumed = await paintedFrame(video);
  expect(await paintedFrame(video)).toBeGreaterThan(resumed);
  expect(tickets).toBe(2);
  expect(Math.min(...sequences.get(2)!)).toBeGreaterThan(before);
  await card.getByRole("combobox").selectOption("south");
  await expect(video).toHaveCount(0);
  // A camera may permit native loading while blocking the script's manifest request.
  blockScriptRead = true;
  await play.click();
  await expect(video).toHaveAttribute(
    "src",
    /\/cvci-test-live\/3\/index\.m3u8$/,
    { timeout: 15000 },
  );
  expect(blockedScriptRequests).toBeGreaterThan(0);
  expect(tickets).toBe(3);
  await expect(card.getByRole("button", { name: "暂停" })).toBeVisible({
    timeout: 15000,
  });
  await card.getByRole("button", { name: "关闭" }).click();
  await expect(video).toHaveCount(0);
  // Browsers with native HLS but no compatible MSE decoder start on the direct URL.
  blockScriptRead = false;
  await page.evaluate(() => {
    Object.defineProperty(MediaSource, "isTypeSupported", {
      configurable: true,
      value: () => false,
    });
  });
  await play.click();
  await expect(video).toHaveAttribute(
    "src",
    /\/cvci-test-live\/4\/index\.m3u8$/,
  );
  await card.getByRole("button", { name: "关闭" }).click();
  await expect(video).toHaveCount(0);
  directFile = true;
  await play.click();
  await expect(card.getByRole("button", { name: "暂停" })).toBeVisible();
  await expect(video).toHaveAttribute("src", /\/cvci-test-live\/5\/clip\.mp4$/);
  await card.getByRole("button", { name: "关闭" }).click();
  granted = false;
  await play.click();
  await expect(card.getByRole("alert")).toHaveText("当前账号无权播放此通道。");
  await expect(video).toHaveCount(0);
});
