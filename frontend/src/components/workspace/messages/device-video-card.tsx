"use client";

import type Hls from "hls.js";
import { useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { fetch as authenticatedFetch } from "@/core/api/fetcher";
import type { DeviceVideo } from "@/core/cvci-video/tool-result";

function playbackSource(link: unknown, sourceType: unknown): URL | null {
  if (typeof link !== "string" || /[\\#\s]/.test(link) || !URL.canParse(link))
    return null;
  const url = new URL(link);
  if (
    !["https:", "http:"].includes(url.protocol) ||
    url.username ||
    url.password ||
    (location.protocol === "https:" && url.protocol === "http:")
  )
    return null;
  // Only the trusted click-time response can identify a tokenized ICC feed.
  if (sourceType === "ICC") {
    if (
      !/\.m3u8$/i.test(url.pathname) ||
      url.search.includes("&") ||
      !url.searchParams.get("token")?.trim()
    )
      return null;
  } else if (link.includes("?")) {
    return null;
  }
  return url;
}

export function DeviceVideoCard({
  threadId,
  card,
}: {
  threadId: string;
  card: DeviceVideo;
}) {
  const [channel, setChannel] = useState(card.channels[0]!);
  const [open, setOpen] = useState(false);
  const [connection, setConnection] = useState(0);
  const [state, setState] = useState<
    "loading" | "playing" | "paused" | "closed"
  >("closed");
  const [error, setError] = useState("");
  const media = useRef<HTMLVideoElement>(null);
  const userPaused = useRef(false);
  useEffect(() => {
    const element = media.current;
    if (!open || !element) return;
    const abort = new AbortController();
    let player: Hls | undefined;
    let nativeFallback: (() => void) | undefined;
    let frame: number | undefined;
    let started = false;
    let autoplay = true;
    userPaused.current = false;
    const fail = (message: string) => {
      if (abort.signal.aborted) return;
      setError(message);
      setOpen(false);
      setState("closed");
    };
    const firstFrameTimeout = () =>
      window.setTimeout(() => fail("连接超时，请检查通道网络或重试。"), 20000);
    let timeout = firstFrameTimeout();
    element.addEventListener(
      "canplay",
      () => {
        if (!autoplay || userPaused.current) return;
        autoplay = false;
        void element.play().catch((reason: unknown) => {
          if (
            !abort.signal.aborted &&
            reason instanceof DOMException &&
            reason.name === "NotAllowedError"
          ) {
            window.clearTimeout(timeout);
            setState("paused");
          }
        });
      },
      {
        signal: abort.signal,
      },
    );
    element.addEventListener(
      "playing",
      () => {
        const rendered = () => {
          if (abort.signal.aborted || element.paused) return;
          window.clearTimeout(timeout);
          started = true;
          setState("playing");
        };
        if (typeof element.requestVideoFrameCallback === "function") {
          if (frame !== undefined) element.cancelVideoFrameCallback(frame);
          frame = element.requestVideoFrameCallback(rendered);
        } else rendered();
      },
      {
        signal: abort.signal,
      },
    );
    element.addEventListener(
      "pause",
      () => {
        if (started) setState("paused");
      },
      {
        signal: abort.signal,
      },
    );
    element.addEventListener(
      "error",
      () => {
        if (!element.error) return;
        if (nativeFallback) nativeFallback();
        else fail("视频源不可达或编码不受支持。");
      },
      { signal: abort.signal },
    );
    async function connect() {
      const response = await authenticatedFetch(
        `/api/threads/${encodeURIComponent(threadId)}/device-videos/${card.cardId}/${encodeURIComponent(channel)}`,
        {
          method: "POST",
          cache: "no-store",
          redirect: "error",
          signal: abort.signal,
        },
      );
      if (!response.ok)
        return fail(
          response.status === 403
            ? "当前账号无权播放此通道。"
            : "未能打开该通道，请重试。",
        );
      const { playbackUrl, sourceType } = (await response.json()) as {
        playbackUrl: unknown;
        sourceType?: unknown;
      };
      const url = playbackSource(playbackUrl, sourceType);
      if (!url) return fail("当前页面无法使用这个视频地址。");
      if (abort.signal.aborted || !element) return;
      if (/\.(mp4|webm)$/i.test(url.pathname)) {
        element.src = url.href;
        return;
      }
      const nativeHls = Boolean(
        element.canPlayType("application/vnd.apple.mpegurl"),
      );
      const { default: HlsPlayer } = await import("hls.js");
      if (abort.signal.aborted) return;
      if (!HlsPlayer.isSupported()) {
        if (!nativeHls) return fail("当前浏览器无法播放此视频格式。");
        element.src = url.href;
        return;
      }
      // Some Chromium builds report playable native HLS without producing a video frame.
      if (nativeHls)
        nativeFallback = () => {
          nativeFallback = undefined;
          if (started && !userPaused.current) {
            setState("loading");
            timeout = firstFrameTimeout();
          }
          started = false;
          autoplay = true;
          const previous = player;
          player = undefined;
          previous?.destroy();
          if (!abort.signal.aborted) element.src = url.href;
        };
      const active = new HlsPlayer();
      player = active;
      active.on(HlsPlayer.Events.ERROR, (_event, details) => {
        if (!details.fatal || abort.signal.aborted || player !== active) return;
        if (nativeFallback) nativeFallback();
        else fail("视频流读取失败，请检查网络和通道。");
      });
      active.attachMedia(element);
      active.loadSource(url.href);
    }
    void connect().catch(() => fail("获取视频源失败。"));
    return () => {
      abort.abort();
      window.clearTimeout(timeout);
      if (frame !== undefined) element.cancelVideoFrameCallback(frame);
      player?.destroy();
      element.pause();
      element.removeAttribute("src");
      element.load();
    };
  }, [open, channel, card.cardId, threadId, connection]);

  function play() {
    setError("");
    if (!open) {
      setState("loading");
      setOpen(true);
      return;
    }
    const el = media.current;
    if (!el) return;
    if (state === "playing") {
      userPaused.current = true;
      el.pause();
      return;
    }
    // A resumed live stream needs a fresh viewer ticket and the current live edge.
    setState("loading");
    setConnection((current) => current + 1);
  }
  return (
    <section
      aria-label="设备实时监控"
      className="space-y-3 rounded-lg border p-4"
    >
      <strong>设备实时监控</strong>
      <div className="flex items-center gap-2">
        {card.channels.length > 1 && (
          <label>
            视频通道{" "}
            <select
              value={channel}
              onChange={(e) => {
                setOpen(false);
                setState("closed");
                setError("");
                setChannel(e.target.value);
              }}
            >
              {card.channels.map((code, index) => (
                <option key={code} value={code}>
                  {/^ICC-[0-9a-f]{16}$/.test(code) ? `视频 ${index + 1}` : code}
                </option>
              ))}
            </select>
          </label>
        )}
        <Button size="sm" onClick={play} disabled={state === "loading"}>
          {state === "loading"
            ? "正在连接"
            : state === "playing"
              ? "暂停"
              : state === "paused"
                ? "继续播放"
                : "播放"}
        </Button>
        {open && (
          <Button
            size="sm"
            variant="outline"
            onClick={() => {
              setOpen(false);
              setState("closed");
            }}
          >
            关闭
          </Button>
        )}
      </div>
      {open && (
        <video
          ref={media}
          muted
          playsInline
          className="aspect-video w-full rounded bg-black"
        />
      )}
      {state === "paused" && (
        <p className="text-sm">直播暂停，继续后回到实时画面。</p>
      )}
      {error && <p role="alert">{error}</p>}
    </section>
  );
}
