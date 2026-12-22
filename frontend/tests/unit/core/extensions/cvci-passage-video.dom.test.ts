import { afterEach, beforeEach, expect, rs, test } from "@rstest/core";

import { mount } from "../../../../../backend/extensions/sources/deerflow-extension-cvci-passage-video/deerflow_extension_cvci_passage_video/static/index.mjs";

const players = rs.hoisted(() => ({
  list: [] as Array<{ destroy: ReturnType<typeof rs.fn>; source: string }>,
}));
rs.mock(
  "../../../../../backend/extensions/sources/deerflow-extension-cvci-passage-video/deerflow_extension_cvci_passage_video/static/hls.light.mjs",
  () => ({
    default: class {
      static isSupported() {
        return true;
      }
      static Events = { ERROR: "error" };
      destroy = rs.fn();
      source = "";
      constructor() {
        players.list.push(this);
      }
      on() {
        return undefined;
      }
      loadSource(value: string) {
        this.source = value;
      }
      attachMedia() {
        return undefined;
      }
    },
  }),
);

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
function context(
  request: (path: string, init: RequestInit) => Promise<Response>,
  signal = new AbortController().signal,
) {
  return {
    namespace: "cvci-passage-video",
    locale: "zh-CN",
    settings: {},
    threadId: "thread-1",
    payload,
    request,
    signal,
    callBackend: rs.fn(),
  };
}
function response(count = 2) {
  return new Response(
    JSON.stringify({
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
      ].slice(0, count),
      missingRanges: [
        { startTime: "2026-12-11T03:59:50Z", endTime: "2026-12-11T04:00:00Z" },
      ],
    }),
  );
}
const flush = async () => {
  for (let index = 0; index < 30; index += 1) await Promise.resolve();
};
const buttons = (root: HTMLElement) => [...root.querySelectorAll("button")];
const click = (root: HTMLElement, label: string) =>
  buttons(root)
    .find((b) => b.textContent === label)!
    .click();

beforeEach(() => {
  players.list.length = 0;
  rs.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(
    () => undefined,
  );
  rs.spyOn(HTMLMediaElement.prototype, "load").mockImplementation(
    () => undefined,
  );
  rs.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue(undefined);
  rs.spyOn(HTMLDialogElement.prototype, "showModal").mockImplementation(
    function (this: HTMLDialogElement) {
      this.open = true;
    },
  );
  rs.spyOn(HTMLDialogElement.prototype, "close").mockImplementation(function (
    this: HTMLDialogElement,
  ) {
    this.open = false;
  });
});
afterEach(() => {
  document.body.replaceChildren();
  rs.useRealTimers();
  rs.restoreAllMocks();
});

test("a single recording loops on the same player until closed", async () => {
  const root = document.createElement("div");
  document.body.append(root);
  const request = rs.fn(async () => response(1));
  const controller = mount(root, context(request));
  click(root, "查看视频");
  await flush();
  const video = root.querySelector("video")!;
  Object.defineProperty(video, "seekable", {
    value: { length: 1, start: () => 0.08 },
  });
  for (let i = 0; i < 2; i++) {
    video.currentTime = 10;
    video.dispatchEvent(new Event("ended"));
    await flush();
    expect(video.currentTime).toBe(0.08);
    expect(root.querySelector("video")).toBe(video);
    expect(players.list).toHaveLength(1);
  }
  expect(request).toHaveBeenCalledTimes(1);
  click(root, "关闭");
  video.dispatchEvent(new Event("ended"));
  expect(players.list[0]?.destroy).toHaveBeenCalledTimes(1);
  expect(root.querySelector("video")).toBeNull();
  controller.dispose();
});

test("multiple recordings return to the first segment without a new session", async () => {
  const root = document.createElement("div");
  document.body.append(root);
  const request = rs.fn(async () => response());
  const controller = mount(root, context(request));
  click(root, "查看视频");
  await flush();
  for (const expected of ["片段 2 / 2", "片段 1 / 2"]) {
    root.querySelector("video")!.dispatchEvent(new Event("ended"));
    await flush();
    expect(root.textContent).toContain(expected);
  }
  expect(request).toHaveBeenCalledTimes(1);
  expect(players.list[2]?.source).toBe(players.list[0]?.source);
  controller.dispose();
});

test("card requests recordings only on click, plays ordered segments and renews after close", async () => {
  const root = document.createElement("div");
  document.body.append(root);
  const request = rs.fn(async (_path: string, _init: RequestInit) =>
    response(),
  );
  const controller = mount(root, context(request));
  expect(request).not.toHaveBeenCalled();
  click(root, "查看视频");
  await flush();
  expect(request.mock.calls[0]?.[0]).toBe(
    `/api/threads/thread-1/passage-videos/${item.cardId}`,
  );
  expect(root.textContent).toContain("缺少录像");
  expect(root.textContent).not.toContain("synthetic");
  expect(players.list).toHaveLength(1);
  root.querySelector("video")!.dispatchEvent(new Event("ended"));
  await flush();
  expect(players.list).toHaveLength(2);
  expect(players.list[0]?.destroy).toHaveBeenCalledTimes(1);
  expect(root.textContent).toContain("片段 2 / 2");
  click(root, "关闭");
  expect(players.list[1]?.destroy).toHaveBeenCalledTimes(1);
  expect(root.querySelector("dialog")).toBeNull();
  click(root, "查看视频");
  await flush();
  expect(request).toHaveBeenCalledTimes(2);
  controller.dispose();
  expect(root.textContent).toBe("");
  expect(players.list[2]?.destroy).toHaveBeenCalledTimes(1);
});

test("abort/unmount cancels outstanding requests and fences late responses", async () => {
  const root = document.createElement("div");
  document.body.append(root);
  let resolve!: (value: Response) => void;
  const request = rs.fn(
    (_path: string, _init: RequestInit) =>
      new Promise<Response>((done) => {
        resolve = done;
      }),
  );
  const abort = new AbortController();
  mount(root, context(request, abort.signal));
  click(root, "查看视频");
  const signal = request.mock.calls[0]![1].signal;
  abort.abort();
  expect(signal?.aborted).toBe(true);
  resolve(response());
  await flush();
  expect(players.list).toHaveLength(0);
  expect(root.textContent).toBe("");
});

test("failed click supports retry without rendering server error URLs", async () => {
  const root = document.createElement("div");
  document.body.append(root);
  const request = rs.fn(
    async (_path: string, _init: RequestInit) =>
      new Response("https://media.example/a.m3u8?token=synthetic", {
        status: 403,
      }),
  );
  const controller = mount(root, context(request));
  click(root, "查看视频");
  await flush();
  expect(root.textContent).toContain("无权");
  expect(root.textContent).not.toContain("synthetic");
  request.mockImplementation(async () => response());
  click(root, "重新获取视频");
  await flush();
  expect(players.list).toHaveLength(1);
  controller.dispose();
});

test("known upstream machine codes distinguish missing recordings from stale references", async () => {
  for (const [code, expected] of [
    ["ICC_RECORDING_NOT_FOUND", "没有可用录像"],
    ["ICC_VIDEO_DEVICE_AMBIGUOUS", "多个同名视频设备"],
    ["ICC_VIDEO_CHANNEL_AMBIGUOUS", "多个通道"],
    ["NOT_FOUND", "播放引用已失效"],
  ]) {
    const root = document.createElement("div");
    document.body.append(root);
    const request = rs.fn(async (_path: string, _init: RequestInit) =>
      Response.json(
        { detail: { code, message: "sensitive upstream body" } },
        { status: 404 },
      ),
    );
    const controller = mount(root, context(request));
    click(root, "查看视频");
    await flush();
    expect(root.textContent).toContain(expected);
    expect(root.textContent).not.toContain("sensitive upstream body");
    controller.dispose();
  }
});

function downloadCapture() {
  const saved: Array<{ filename: string; href: string }> = [];
  const blobs: Blob[] = [];
  const create = rs.spyOn(URL, "createObjectURL").mockImplementation((blob) => {
    blobs.push(blob as Blob);
    return `blob:fixture-${blobs.length}`;
  });
  const revoke = rs
    .spyOn(URL, "revokeObjectURL")
    .mockImplementation(() => undefined);
  rs.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
    this: HTMLAnchorElement,
  ) {
    saved.push({ filename: this.download, href: this.href });
  });
  return { saved, blobs, create, revoke };
}

function mp4() {
  return new Response("synthetic-mp4", {
    headers: { "Content-Type": "video/mp4", "Content-Length": "13" },
  });
}

test("download starts only after click and freezes the selected segment while playback continues", async () => {
  const captures = downloadCapture();
  const root = document.createElement("div");
  document.body.append(root);
  let resolve!: (reply: Response) => void;
  const pending = new Promise<Response>((done) => {
    resolve = done;
  });
  const request = rs.fn(async (path: string, _init: RequestInit) =>
    path.includes("/passage-video-downloads/") ? pending : response(),
  );
  const controller = mount(root, context(request));
  click(root, "查看视频");
  await flush();
  expect(request).toHaveBeenCalledTimes(1);
  const download = buttons(root).find((b) => b.textContent === "下载当前片段")!;
  expect(download.disabled).toBe(false);
  const originalVideo = root.querySelector("video")!;
  download.click();
  expect(request.mock.calls[1]?.[0]).toBe(
    `/api/threads/thread-1/passage-video-downloads/${item.cardId}`,
  );
  expect(JSON.parse(request.mock.calls[1]![1].body as string)).toEqual({
    segmentIndex: 0,
    expectedStartTime: "2026-12-11T03:59:40Z",
    expectedEndTime: "2026-12-11T03:59:50Z",
  });
  expect(download.disabled).toBe(true);
  expect(
    buttons(root).find((b) => b.textContent === "重新获取视频")!.disabled,
  ).toBe(true);
  expect(root.querySelector("video")).toBe(originalVideo);
  expect(players.list[0]?.destroy).not.toHaveBeenCalled();
  originalVideo.dispatchEvent(new Event("ended"));
  await flush();
  expect(root.textContent).toContain("片段 2 / 2");
  resolve(mp4());
  await flush();
  expect(captures.saved).toEqual([
    {
      filename: `passage-${item.passageId}-segment-1.mp4`,
      href: "blob:fixture-1",
    },
  ]);
  expect(captures.blobs[0]?.type).toBe("video/mp4");
  expect(captures.blobs[0]?.size).toBe(13);
  expect(root.textContent).toContain("已开始保存片段 1");
  expect(download.disabled).toBe(false);
  click(root, "关闭");
  expect(captures.revoke).toHaveBeenCalledExactlyOnceWith("blob:fixture-1");
  controller.dispose();
  expect(captures.revoke).toHaveBeenCalledTimes(1);
});

test("download JSON and invalid or oversized files never become MP4 attachments, and failure allows retry", async () => {
  const cases = [
    [
      Response.json(
        { detail: { code: "ICC_DOWNLOAD_CHANGED", message: "private-token" } },
        { status: 409 },
      ),
      "已变化",
    ],
    [
      Response.json({
        detail: { code: "ICC_DOWNLOAD_FAILED", message: "private-token" },
      }),
      "下载失败",
    ],
    [
      new Response("private-token", {
        headers: { "Content-Type": "text/html" },
      }),
      "格式异常",
    ],
    [
      new Response("small", {
        headers: {
          "Content-Type": "video/mp4",
          "Content-Length": String(64 * 1024 * 1024 + 1),
        },
      }),
      "超过 64 MiB",
    ],
    [
      new Response("", { headers: { "Content-Type": "video/mp4" } }),
      "格式异常",
    ],
    [
      Response.json(
        { detail: { code: "AUTH_REQUIRED", message: "private-token" } },
        { status: 403 },
      ),
      "登录状态已失效",
    ],
    [
      new Response("short", {
        headers: { "Content-Type": "video/mp4", "Content-Length": "6" },
      }),
      "格式异常",
    ],
  ] as const;
  const captures = downloadCapture();
  for (const [badReply, expected] of cases) {
    const root = document.createElement("div");
    document.body.append(root);
    let reply = badReply;
    const request = rs.fn(async (path: string, _init: RequestInit) =>
      path.includes("/passage-video-downloads/") ? reply : response(),
    );
    const controller = mount(root, context(request));
    click(root, "查看视频");
    await flush();
    click(root, "下载当前片段");
    await flush();
    expect(captures.create).not.toHaveBeenCalled();
    expect(root.querySelector(".download-status")?.textContent).toContain(
      expected,
    );
    expect(root.textContent).not.toContain("private-token");
    expect(root.querySelector("video")).not.toBeNull();
    expect(
      buttons(root).find((b) => b.textContent === "下载当前片段")!.disabled,
    ).toBe(false);
    reply = mp4();
    click(root, "下载当前片段");
    await flush();
    expect(captures.saved).toHaveLength(1);
    controller.dispose();
    root.remove();
    captures.saved.length = 0;
    captures.create.mockClear();
  }
});

test("closing and aborting a chat cancel download and ignore late responses", async () => {
  const captures = downloadCapture();
  for (const closeViaAbort of [false, true]) {
    const root = document.createElement("div");
    document.body.append(root);
    const chat = new AbortController();
    let resolve!: (reply: Response) => void;
    const pending = new Promise<Response>((done) => {
      resolve = done;
    });
    const request = rs.fn(async (path: string, _init: RequestInit) =>
      path.includes("/passage-video-downloads/") ? pending : response(),
    );
    const controller = mount(root, context(request, chat.signal));
    click(root, "查看视频");
    await flush();
    click(root, "下载当前片段");
    const signal = request.mock.calls[1]![1].signal!;
    if (closeViaAbort) chat.abort();
    else click(root, "关闭");
    expect(signal.aborted).toBe(true);
    resolve(mp4());
    await flush();
    expect(captures.saved).toHaveLength(0);
    expect(captures.create).not.toHaveBeenCalled();
    expect(root.querySelector("dialog")).toBeNull();
    controller.dispose();
    root.remove();
  }
});

test("single-segment download is labeled correctly and releases its URL after browser save starts", async () => {
  rs.useFakeTimers();
  const captures = downloadCapture();
  const root = document.createElement("div");
  document.body.append(root);
  const request = rs.fn(async (path: string, _init: RequestInit) => {
    if (path.includes("/passage-video-downloads/")) return mp4();
    const session = await response().json();
    session.segments = session.segments.slice(0, 1);
    return Response.json(session);
  });
  const controller = mount(root, context(request));
  click(root, "查看视频");
  await flush();
  expect(
    buttons(root).find((b) => b.textContent === "下载录像")!.disabled,
  ).toBe(false);
  click(root, "下载录像");
  await flush();
  expect(captures.saved).toHaveLength(1);
  expect(captures.revoke).not.toHaveBeenCalled();
  rs.advanceTimersByTime(30000);
  expect(captures.revoke).toHaveBeenCalledExactlyOnceWith("blob:fixture-1");
  controller.dispose();
});

test("download has a separate 180-second timeout and leaves the player available", async () => {
  rs.useFakeTimers();
  const captures = downloadCapture();
  const root = document.createElement("div");
  document.body.append(root);
  const request = rs.fn(async (path: string, init: RequestInit) => {
    if (!path.includes("/passage-video-downloads/")) return response();
    return new Promise<Response>((_resolve, reject) => {
      init.signal!.addEventListener(
        "abort",
        () => reject(new DOMException("Canceled", "AbortError")),
        { once: true },
      );
    });
  });
  const controller = mount(root, context(request));
  click(root, "查看视频");
  await flush();
  const video = root.querySelector("video")!;
  video.dispatchEvent(new Event("canplay"));
  click(root, "下载当前片段");
  rs.advanceTimersByTime(179999);
  expect(request.mock.calls[1]![1].signal!.aborted).toBe(false);
  rs.advanceTimersByTime(1);
  await flush();
  expect(request.mock.calls[1]![1].signal!.aborted).toBe(true);
  expect(root.querySelector(".download-status")?.textContent).toContain(
    "下载超时",
  );
  expect(root.querySelector("video")).toBe(video);
  expect(captures.saved).toHaveLength(0);
  expect(
    buttons(root).find((b) => b.textContent === "下载当前片段")!.disabled,
  ).toBe(false);
  controller.dispose();
});

test("closing during MP4 body receipt cancels the body and never saves a partial file", async () => {
  const captures = downloadCapture();
  const cancel = rs.fn();
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      controller.enqueue(new Uint8Array([1, 2, 3]));
    },
    cancel,
  });
  const root = document.createElement("div");
  document.body.append(root);
  const request = rs.fn(async (path: string, _init: RequestInit) =>
    path.includes("/passage-video-downloads/")
      ? new Response(stream, { headers: { "Content-Type": "video/mp4" } })
      : response(),
  );
  const controller = mount(root, context(request));
  click(root, "查看视频");
  await flush();
  click(root, "下载当前片段");
  await flush();
  expect(captures.saved).toHaveLength(0);
  click(root, "关闭");
  await flush();
  expect(cancel).toHaveBeenCalledTimes(1);
  expect(captures.create).not.toHaveBeenCalled();
  controller.dispose();
});

test("MP4 bodies without a content length remain bounded to 64 MiB", async () => {
  const captures = downloadCapture();
  const cancel = rs.fn();
  // Reuse one chunk so this boundary test does not allocate a large test file.
  const chunk = new Uint8Array(1024 * 1024);
  const stream = new ReadableStream<Uint8Array>({
    pull(controller) {
      controller.enqueue(chunk);
    },
    cancel,
  });
  const root = document.createElement("div");
  document.body.append(root);
  const request = rs.fn(async (path: string, _init: RequestInit) =>
    path.includes("/passage-video-downloads/")
      ? new Response(stream, { headers: { "Content-Type": "video/mp4" } })
      : response(),
  );
  const controller = mount(root, context(request));
  click(root, "查看视频");
  await flush();
  click(root, "下载当前片段");
  for (let index = 0; index < 10; index += 1) await flush();
  expect(root.querySelector(".download-status")?.textContent).toContain(
    "超过 64 MiB",
  );
  expect(cancel).toHaveBeenCalledTimes(1);
  expect(captures.create).not.toHaveBeenCalled();
  controller.dispose();
});
