import { instant, parsePayload, parseSession } from "./model.mjs";

const MAX_DOWNLOAD_BYTES = 64 * 1024 * 1024;

const words = {
  zh: {
    title: "过车记录",
    video: "查看视频",
    close: "关闭",
    retry: "重新获取视频",
    download: "下载录像",
    downloadCurrent: "下载当前片段",
    downloading: "正在下载…",
    downloadPreparing: "正在生成并下载录像，请稍候…",
    downloadStarted: (index) => `已开始保存片段 ${index}。`,
    downloadFailed: "录像下载失败，请稍后重试。",
    downloadTimeout: "录像下载超时，请重试。",
    unknown: "未记录",
    time: "抓拍时间（北京时间）",
    plate: "车牌号码",
    place: "抓拍地点",
    operation: "操作",
    summary: (total, page, count) =>
      `共 ${total} 条 · 第 ${page} 页 · 本页 ${count} 条`,
    range: "查询范围（北京时间）",
    more: "还有更多记录，可继续让助手查询下一页。",
    empty: "此范围内未查询到已同步的过车记录。",
    window: "目标录像：抓拍前后各 20 秒",
    loading: "正在查询可用录像…",
    preparing: "正在加载录像…",
    playing: "正在循环播放",
    play: "视频已就绪，请点击播放。",
    none: "抓拍前后 20 秒内没有可用录像。",
    failed: "录像暂时无法播放，请重新获取后重试。",
    unavailable: "无法获取录像，请稍后重试。",
    expired: "播放会话已过期，请重新获取视频。",
    forbidden: "当前账号无权查看这条记录的录像。",
    missing: "以下时间缺少录像，仅播放可用片段：",
    coverage: "实际覆盖（北京时间）：",
    part: (index, total) => `片段 ${index} / ${total}`,
    all: "此列表仅展示已同步记录；点击后检查录像是否可用。",
    errors: {
      ICC_RECORDING_NOT_FOUND: "抓拍前后 20 秒内没有可用录像。",
      ICC_CAPTURE_SOURCE_MISSING: "记录缺少原始抓拍地点或时间，无法匹配录像。",
      ICC_SOURCE_CHANGED: "此记录来源的 ICC 环境与当前配置不一致。",
      ICC_VIDEO_DEVICE_NOT_FOUND: "没有找到与原始抓拍地点同名的视频设备。",
      ICC_VIDEO_DEVICE_AMBIGUOUS: "存在多个同名视频设备，需要先明确设备映射。",
      ICC_VIDEO_CHANNEL_NOT_FOUND: "匹配的视频设备没有可用视频通道。",
      ICC_VIDEO_CHANNEL_AMBIGUOUS: "视频设备存在多个通道，需要先明确回放通道。",
      ICC_SETTINGS_REQUIRED: "请先在系统管理的 ICC 管理中配置连接。",
      ICC_AUTH_FAILED: "ICC 认证失败，请管理员检查连接凭证。",
      ICC_REQUEST_FAILED: "ICC 服务请求失败，请稍后重试。",
      ICC_RESPONSE_INVALID: "ICC 返回的数据格式异常，请联系管理员。",
      UPSTREAM_TIMEOUT: "ICC 服务请求超时，请重新获取视频。",
      ACCESS_DENIED: "当前账号无权查看这条记录的录像。",
      AUTH_REQUIRED: "登录状态已失效，请重新登录后查看录像。",
      IDENTITY_MISMATCH: "当前账号身份已变化，请刷新页面后重试。",
      NOT_FOUND: "播放引用已失效，请重新查询过车记录。",
      ICC_DOWNLOAD_RANGE_INVALID: "录像片段不可用，请重新获取视频。",
      ICC_DOWNLOAD_CHANGED: "录像片段已变化，请重新获取视频后再下载。",
      ICC_DOWNLOAD_TOO_LARGE: "录像文件过大，超过 64 MiB 下载上限。",
      ICC_DOWNLOAD_INVALID: "录像文件不完整或格式异常，请稍后重试。",
      ICC_DOWNLOAD_FAILED: "录像下载失败，请稍后重试。",
    },
  },
  en: {
    title: "Passage records",
    video: "View video",
    close: "Close",
    retry: "Get fresh video",
    download: "Download recording",
    downloadCurrent: "Download current segment",
    downloading: "Downloading…",
    downloadPreparing: "Preparing and downloading the recording…",
    downloadStarted: (index) => `Saving segment ${index} has started.`,
    downloadFailed: "The recording could not be downloaded. Please retry.",
    downloadTimeout: "The recording download timed out. Please retry.",
    unknown: "Not recorded",
    time: "Capture time (Beijing)",
    plate: "Plate",
    place: "Capture place",
    operation: "Action",
    summary: (total, page, count) =>
      `${total} records · Page ${page} · ${count} on this page`,
    range: "Search range (Beijing)",
    more: "More records are available. Ask the assistant for the next page.",
    empty: "No synchronized passages were found in this range.",
    window: "Requested video: 20 seconds before and after capture",
    loading: "Checking available recordings…",
    preparing: "Loading video…",
    playing: "Playing on repeat",
    play: "Video is ready. Press play to continue.",
    none: "No recording is available within 20 seconds before and after capture.",
    failed: "The recording could not be played. Get a fresh video and retry.",
    unavailable: "The recording is unavailable. Please try again later.",
    expired: "This playback session expired. Get a fresh video.",
    forbidden: "Your account cannot view this recording.",
    missing:
      "Recording is missing for these times; available segments will play:",
    coverage: "Available coverage (Beijing):",
    part: (index, total) => `Segment ${index} / ${total}`,
    all: "Only synchronized passages appear here. Recordings are checked when you click.",
    errors: {
      ICC_RECORDING_NOT_FOUND:
        "No recording is available within 20 seconds before and after capture.",
      ICC_CAPTURE_SOURCE_MISSING:
        "The original capture place or time is missing from this record.",
      ICC_SOURCE_CHANGED:
        "This record belongs to a different ICC environment than the current configuration.",
      ICC_VIDEO_DEVICE_NOT_FOUND:
        "No video device exactly matches the original capture place.",
      ICC_VIDEO_DEVICE_AMBIGUOUS:
        "Multiple video devices match this place. Configure an unambiguous mapping.",
      ICC_VIDEO_CHANNEL_NOT_FOUND:
        "The matching video device has no available video channel.",
      ICC_VIDEO_CHANNEL_AMBIGUOUS:
        "Multiple video channels match. Configure the playback channel first.",
      ICC_SETTINGS_REQUIRED:
        "Configure the connection in System Management → ICC Management first.",
      ICC_AUTH_FAILED:
        "ICC authentication failed. Ask an administrator to check its credentials.",
      ICC_REQUEST_FAILED: "The ICC request failed. Try again later.",
      ICC_RESPONSE_INVALID:
        "ICC returned invalid data. Contact an administrator.",
      UPSTREAM_TIMEOUT:
        "The ICC service timed out. Get a fresh video and retry.",
      ACCESS_DENIED: "Your account cannot view this recording.",
      AUTH_REQUIRED: "Your login expired. Sign in again to view the recording.",
      IDENTITY_MISMATCH:
        "The current account changed. Refresh the page and retry.",
      NOT_FOUND:
        "This playback reference expired. Query the passage records again.",
      ICC_DOWNLOAD_RANGE_INVALID:
        "This segment is unavailable. Get a fresh video before downloading.",
      ICC_DOWNLOAD_CHANGED:
        "This recording segment changed. Get a fresh video before downloading.",
      ICC_DOWNLOAD_TOO_LARGE:
        "The recording exceeds the 64 MiB download limit.",
      ICC_DOWNLOAD_INVALID:
        "The recording file is incomplete or invalid. Please retry later.",
      ICC_DOWNLOAD_FAILED:
        "The recording could not be downloaded. Please retry later.",
    },
  },
};

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}
function button(label, className) {
  const element = node("button", className, label);
  element.type = "button";
  return element;
}

function downloadFailure(code) {
  return Object.assign(new Error("Recording download failed"), { code });
}

async function readDownload(response, signal) {
  const rejectFile = (code) => {
    void response.body?.cancel().catch(() => undefined);
    throw downloadFailure(code);
  };
  const length = response.headers.get("content-length");
  if (length !== null && (!/^\d+$/.test(length) || Number(length) === 0))
    rejectFile("ICC_DOWNLOAD_INVALID");
  if (length !== null && Number(length) > MAX_DOWNLOAD_BYTES)
    rejectFile("ICC_DOWNLOAD_TOO_LARGE");
  if (!response.body) throw downloadFailure("ICC_DOWNLOAD_INVALID");
  const reader = response.body.getReader();
  const chunks = [];
  let size = 0;
  const cancel = () => {
    void reader.cancel().catch(() => undefined);
  };
  signal.addEventListener("abort", cancel, { once: true });
  try {
    while (true) {
      signal.throwIfAborted();
      const { value, done } = await reader.read();
      signal.throwIfAborted();
      if (done) break;
      if (value.byteLength > MAX_DOWNLOAD_BYTES - size) {
        cancel();
        throw downloadFailure("ICC_DOWNLOAD_TOO_LARGE");
      }
      chunks.push(value);
      size += value.byteLength;
    }
  } catch (error) {
    cancel();
    throw error;
  } finally {
    signal.removeEventListener("abort", cancel);
    reader.releaseLock();
  }
  if (!size || (length !== null && Number(length) !== size))
    throw downloadFailure("ICC_DOWNLOAD_INVALID");
  return new Blob(chunks, { type: "video/mp4" });
}

export function mount(root, context) {
  if (context.namespace !== "cvci-passage-video")
    throw new Error("Invalid namespace");
  const data = parsePayload(context.payload);
  const zh = context.locale.toLowerCase().startsWith("zh");
  const copy = words[zh ? "zh" : "en"];
  const errorText = (code, status) =>
    typeof code === "string" && Object.hasOwn(copy.errors, code)
      ? copy.errors[code]
      : status === 403
        ? copy.forbidden
        : status === 404 || status === 410
          ? copy.expired
          : copy.unavailable;
  const downloadErrorText = (code, status) =>
    code === "UPSTREAM_TIMEOUT"
      ? copy.downloadTimeout
      : typeof code === "string" && Object.hasOwn(copy.errors, code)
        ? copy.errors[code]
        : status === 401 || status === 403
          ? copy.forbidden
          : copy.downloadFailed;
  const formatter = new Intl.DateTimeFormat(zh ? "zh-CN" : "en-GB", {
    timeZone: "Asia/Shanghai",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hourCycle: "h23",
  });
  const date = (value) => formatter.format(new Date(instant(value)));
  const span = (from, until) => `${date(from)} — ${date(until)}`;
  const stylesheet = node("link");
  stylesheet.rel = "stylesheet";
  stylesheet.href = new URL("./style.css", import.meta.url).href;
  const section = node("section", "passages");
  section.setAttribute("aria-label", copy.title);
  section.append(node("h3", "title", copy.title));
  section.append(
    node(
      "p",
      "summary",
      copy.summary(data.total, data.pageNo, data.items.length),
    ),
  );
  section.append(
    node("p", "hint", `${copy.range}：${span(data.from, data.until)}`),
  );
  const tableWrap = node("div", "table-scroll");
  const table = node("table");
  const header = node("tr");
  for (const label of [copy.time, copy.plate, copy.place, copy.operation]) {
    const th = node("th", "", label);
    th.scope = "col";
    header.append(th);
  }
  const head = node("thead");
  head.append(header);
  const body = node("tbody");
  table.append(head, body);
  for (const item of data.items) {
    const row = node("tr");
    for (const value of [
      date(item.occurredAt),
      item.plate ?? copy.unknown,
      item.sourcePlaceName ?? copy.unknown,
    ])
      row.append(node("td", "", value));
    const action = node("td");
    const view = button(copy.video, "view");
    view.addEventListener("click", () => {
      void open(item, view);
    });
    action.append(view);
    row.append(action);
    body.append(row);
  }
  tableWrap.append(table);
  section.append(
    data.items.length ? tableWrap : node("p", "empty", copy.empty),
  );
  section.append(node("p", "hint", data.hasMore ? copy.more : copy.all));
  root.append(stylesheet, section);

  let disposed = false;
  let dialog = null;
  let requestAbort = null;
  let hls = null;
  let media = null;
  let segments = [];
  let generation = 0;
  let playerGeneration = 0;
  let loadTimer = null;
  let requestTimer = null;
  let downloadAbort = null;
  let downloadTimer = null;
  let downloadGeneration = 0;
  const downloadURLs = new Map();
  let returnFocus = null;

  function stopPlayer() {
    playerGeneration += 1;
    clearTimeout(loadTimer);
    loadTimer = null;
    const active = media;
    media = null;
    if (active) {
      active.onended =
        active.onerror =
        active.oncanplay =
        active.onplaying =
          null;
      active.pause();
    }
    hls?.destroy();
    hls = null;
    if (active) {
      active.removeAttribute("src");
      active.load();
      active.remove();
    }
  }
  function cancelSession() {
    cancelDownload();
    generation += 1;
    requestAbort?.abort();
    requestAbort = null;
    clearTimeout(requestTimer);
    requestTimer = null;
    stopPlayer();
    segments = [];
  }
  function releaseDownloadURL(url) {
    if (!downloadURLs.has(url)) return;
    clearTimeout(downloadURLs.get(url));
    downloadURLs.delete(url);
    URL.revokeObjectURL(url);
  }
  function cancelDownload() {
    downloadGeneration += 1;
    downloadAbort?.abort();
    downloadAbort = null;
    clearTimeout(downloadTimer);
    downloadTimer = null;
    for (const url of downloadURLs.keys()) releaseDownloadURL(url);
  }
  function close() {
    cancelSession();
    if (dialog) {
      const closing = dialog;
      dialog = null;
      if (closing.open) closing.close();
      closing.remove();
    }
    if (!disposed) returnFocus?.focus();
    returnFocus = null;
  }

  async function open(item, focus) {
    if (disposed || context.signal.aborted) return;
    close();
    returnFocus = focus;
    const ownDialog = node("dialog", "video-dialog");
    dialog = ownDialog;
    ownDialog.setAttribute(
      "aria-label",
      `${copy.video} · ${item.plate ?? copy.unknown}`,
    );
    const heading = node("div", "dialog-heading");
    heading.append(node("h3", "title", copy.video));
    const dismiss = button(copy.close, "secondary");
    heading.append(dismiss);
    const details = node(
      "p",
      "details",
      `${item.plate ?? copy.unknown} · ${item.sourcePlaceName ?? copy.unknown} · ${date(item.occurredAt)}`,
    );
    const status = node("p", "status", copy.loading);
    status.setAttribute("role", "status");
    status.setAttribute("aria-live", "polite");
    const coverage = node("div", "coverage");
    const missing = node("div", "missing");
    const stage = node("div", "video-stage");
    const part = node("p", "hint");
    const retry = button(copy.retry, "secondary");
    const download = button(copy.download, "secondary");
    download.disabled = true;
    const actions = node("div", "dialog-actions");
    actions.append(retry, download);
    const downloadStatus = node("p", "download-status");
    downloadStatus.setAttribute("role", "status");
    downloadStatus.setAttribute("aria-live", "polite");
    let loadingSession = true;
    let downloading = false;
    let activeSegmentIndex = 0;
    ownDialog.append(
      heading,
      details,
      node("p", "hint", copy.window),
      status,
      coverage,
      missing,
      stage,
      part,
      actions,
      downloadStatus,
    );
    root.append(ownDialog);
    dismiss.addEventListener("click", close);
    ownDialog.addEventListener("cancel", (event) => {
      event.preventDefault();
      close();
    });
    ownDialog.addEventListener("click", (event) => {
      if (event.target === ownDialog) close();
    });
    ownDialog.addEventListener("close", () => {
      if (dialog === ownDialog) close();
    });
    ownDialog.showModal();
    retry.addEventListener("click", () => {
      void fetchSession();
    });
    download.addEventListener("click", () => {
      void downloadCurrentSegment();
    });

    function updateControls() {
      retry.disabled = loadingSession || downloading;
      download.disabled =
        loadingSession || downloading || !segments[activeSegmentIndex];
      download.textContent = downloading
        ? copy.downloading
        : segments.length > 1
          ? copy.downloadCurrent
          : copy.download;
    }

    function setDownloadStatus(message, error = false) {
      downloadStatus.textContent = message;
      downloadStatus.classList.toggle("error", error);
      downloadStatus.setAttribute("role", error ? "alert" : "status");
    }

    async function downloadCurrentSegment() {
      const segment = segments[activeSegmentIndex];
      if (
        disposed ||
        context.signal.aborted ||
        dialog !== ownDialog ||
        loadingSession ||
        downloading ||
        !segment
      )
        return;
      const index = activeSegmentIndex;
      const expectedStartTime = segment.startTime;
      const expectedEndTime = segment.endTime;
      const ownSession = generation;
      const ownDownload = ++downloadGeneration;
      const controller = new AbortController();
      downloadAbort = controller;
      const alive = () =>
        !disposed &&
        !context.signal.aborted &&
        dialog === ownDialog &&
        generation === ownSession &&
        downloadGeneration === ownDownload;
      let timedOut = false;
      downloading = true;
      updateControls();
      setDownloadStatus(copy.downloadPreparing);
      downloadTimer = setTimeout(() => {
        timedOut = true;
        controller.abort();
      }, 180000);
      try {
        const response = await context.request(
          `/api/threads/${encodeURIComponent(context.threadId)}/passage-video-downloads/${item.cardId}`,
          {
            method: "POST",
            body: JSON.stringify({
              segmentIndex: index,
              expectedStartTime,
              expectedEndTime,
            }),
            signal: controller.signal,
          },
        );
        if (!alive()) return;
        controller.signal.throwIfAborted();
        const mediaType = response.headers
          .get("content-type")
          ?.split(";", 1)[0]
          .trim()
          .toLowerCase();
        if (
          !response.ok ||
          mediaType === "application/json" ||
          mediaType?.endsWith("+json")
        ) {
          let code;
          try {
            code = (await response.json())?.detail?.code;
          } catch {
            /* Do not display upstream error bodies. */
          }
          if (alive())
            setDownloadStatus(downloadErrorText(code, response.status), true);
          return;
        }
        if (mediaType !== "video/mp4") {
          void response.body?.cancel().catch(() => undefined);
          throw downloadFailure("ICC_DOWNLOAD_INVALID");
        }
        const blob = await readDownload(response, controller.signal);
        if (!alive()) return;
        controller.signal.throwIfAborted();
        const url = URL.createObjectURL(blob);
        downloadURLs.set(
          url,
          setTimeout(() => releaseDownloadURL(url), 30000),
        );
        const link = node("a");
        link.href = url;
        link.download = `passage-${item.passageId}-segment-${index + 1}.mp4`;
        link.hidden = true;
        try {
          document.body.append(link);
          link.click();
        } catch {
          releaseDownloadURL(url);
          throw downloadFailure("ICC_DOWNLOAD_FAILED");
        } finally {
          link.remove();
        }
        setDownloadStatus(copy.downloadStarted(index + 1));
      } catch (error) {
        if (alive())
          setDownloadStatus(
            timedOut
              ? copy.downloadTimeout
              : downloadErrorText(error?.code, error?.status),
            true,
          );
      } finally {
        if (alive()) {
          clearTimeout(downloadTimer);
          downloadTimer = null;
          downloadAbort = null;
          downloading = false;
          updateControls();
        }
      }
    }

    async function fetchSession() {
      if (disposed || context.signal.aborted || dialog !== ownDialog) return;
      cancelSession();
      downloading = false;
      loadingSession = true;
      activeSegmentIndex = 0;
      setDownloadStatus("");
      updateControls();
      const ownGeneration = generation;
      const controller = new AbortController();
      requestAbort = controller;
      const alive = () =>
        !disposed &&
        !context.signal.aborted &&
        dialog === ownDialog &&
        generation === ownGeneration;
      status.textContent = copy.loading;
      coverage.replaceChildren();
      missing.replaceChildren();
      part.textContent = "";
      requestTimer = setTimeout(() => controller.abort(), 60000);
      try {
        const response = await context.request(
          `/api/threads/${encodeURIComponent(context.threadId)}/passage-videos/${item.cardId}`,
          { method: "POST", body: "{}", signal: controller.signal },
        );
        if (!alive()) return;
        if (!response.ok) {
          let code;
          try {
            code = (await response.json())?.detail?.code;
          } catch {
            /* Ignore non-JSON upstream error bodies. */
          }
          if (alive()) status.textContent = errorText(code, response.status);
          return;
        }
        const session = parseSession(
          await response.json(),
          item.passageId,
          location.protocol,
        );
        if (!alive()) return;
        segments = session.segments;
        if (session.missingRanges.length) {
          missing.append(node("p", "", copy.missing));
          const ranges = node("ul");
          for (const range of session.missingRanges)
            ranges.append(node("li", "", span(range.startTime, range.endTime)));
          missing.append(ranges);
        }
        if (!segments.length) {
          status.textContent = copy.none;
          return;
        }
        coverage.append(node("p", "", copy.coverage));
        const ranges = node("ul");
        for (const segment of segments)
          ranges.append(
            node("li", "", span(segment.startTime, segment.endTime)),
          );
        coverage.append(ranges);
        void playSegment(0, session.expiresAt, alive);
      } catch (error) {
        if (alive()) status.textContent = errorText(error?.code, error?.status);
      } finally {
        if (alive()) {
          clearTimeout(requestTimer);
          requestTimer = null;
          loadingSession = false;
          updateControls();
        }
      }
    }

    async function playSegment(index, expiresAt, alive) {
      if (!alive()) return;
      stopPlayer();
      activeSegmentIndex = index;
      updateControls();
      if (instant(expiresAt) <= Date.now()) {
        status.textContent = copy.expired;
        return;
      }
      const ownPlayer = playerGeneration;
      const video = node("video");
      media = video;
      video.controls = true;
      video.playsInline = true;
      video.preload = "auto";
      video.setAttribute("aria-label", copy.video);
      video.setAttribute("referrerpolicy", "no-referrer");
      stage.replaceChildren(video);
      part.textContent = copy.part(index + 1, segments.length);
      status.textContent = copy.preparing;
      const current = () =>
        alive() && playerGeneration === ownPlayer && media === video;
      const fail = () => {
        if (!current()) return;
        stopPlayer();
        status.textContent = copy.failed;
      };
      loadTimer = setTimeout(fail, 30000);
      video.oncanplay = () => {
        if (!current()) return;
        video.oncanplay = null;
        clearTimeout(loadTimer);
        loadTimer = null;
        status.textContent = copy.play;
        void video.play().catch(() => {
          if (current()) status.textContent = copy.play;
        });
      };
      video.onplaying = () => {
        if (current()) status.textContent = copy.playing;
      };
      video.onerror = fail;
      video.onended = () => {
        if (!current()) return;
        if (segments.length > 1) {
          void playSegment((index + 1) % segments.length, expiresAt, alive);
          return;
        }
        try {
          // 单段复用已加载的媒体与 HLS 缓冲，不重新请求临时播放地址。
          video.currentTime = video.seekable.length
            ? video.seekable.start(0)
            : 0;
          void video.play().catch(() => {
            if (current()) status.textContent = copy.play;
          });
        } catch {
          fail();
        }
      };
      try {
        const { default: Hls } = await import("./hls.light.mjs");
        if (!current()) return;
        if (Hls.isSupported()) {
          const player = new Hls({ debug: false, enableWorker: true });
          hls = player;
          player.on(Hls.Events.ERROR, (_event, info) => {
            if (info.fatal) fail();
          });
          player.loadSource(segments[index].playbackUrl);
          player.attachMedia(video);
        } else if (video.canPlayType("application/vnd.apple.mpegurl")) {
          video.src = segments[index].playbackUrl;
          video.load();
        } else fail();
      } catch {
        fail();
      }
    }
    await fetchSession();
  }

  function dispose() {
    if (disposed) return;
    disposed = true;
    close();
    root.replaceChildren();
    context.signal.removeEventListener("abort", dispose);
  }
  context.signal.addEventListener("abort", dispose, { once: true });
  if (context.signal.aborted) dispose();
  return { dispose };
}

export default {
  apiVersion: 1,
  module: "cvci-passage-video.v1",
  icon: "file-json",
  toolResultCards: [
    {
      id: "passage-video",
      toolNames: [
        "cvci_query_passages",
        "cvci_preview_passage_video",
        "cvci_cvci_query_passages",
        "cvci_cvci_preview_passage_video",
      ],
      threadRequests: ["passage-videos", "passage-video-downloads"],
      mount,
    },
  ],
};
