import { afterEach, expect, it, rs } from "@rstest/core";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";

import { DeviceVideoCard } from "@/components/workspace/messages/device-video-card";
import { fetch } from "@/core/api/fetcher";
import type { DeviceVideo } from "@/core/cvci-video/tool-result";

rs.mock("@/core/api/fetcher", () => ({ fetch: rs.fn() }));
const { loadSource, destroy } = rs.hoisted(() => ({
  loadSource: rs.fn(),
  destroy: rs.fn(),
}));
rs.mock("hls.js", () => ({
  default: class {
    static isSupported = () => true;
    static Events = { ERROR: "error" };
    on = rs.fn();
    attachMedia = rs.fn();
    loadSource = loadSource;
    destroy = destroy;
  },
}));

const card = {
  version: 1,
  cardId: "00000000-0000-4000-8000-000000004027",
  deviceId: "00000000-0000-4000-8000-000000004028",
  channels: ["ICC-0123456789abcdef"],
} satisfies DeviceVideo;
const live =
  "https://video.example/live/cameraid/123%240/substream/1.m3u8?token=test%3Avalue";

afterEach(() => {
  cleanup();
  rs.resetAllMocks();
});

it("opens a single ICC feed only on click, keeps its URL private and releases playback on close", async () => {
  rs.mocked(fetch).mockResolvedValueOnce(
    Response.json({ sourceType: "ICC", playbackUrl: live }),
  );
  const { container } = render(<DeviceVideoCard threadId="chat" card={card} />);
  expect(screen.queryByRole("combobox")).toBeNull();
  expect(fetch).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "播放" }));
  await waitFor(() => expect(loadSource).toHaveBeenCalledWith(live));
  expect(container.textContent).not.toContain("token=");
  const [url, options] = rs.mocked(fetch).mock.calls[0]!;
  expect(url).toBe(
    `/api/threads/chat/device-videos/${card.cardId}/${card.channels[0]}`,
  );
  expect(options).toMatchObject({
    method: "POST",
    cache: "no-store",
    redirect: "error",
  });
  fireEvent.click(screen.getByRole("button", { name: "关闭" }));
  expect(destroy).toHaveBeenCalledTimes(1);
  expect(options?.signal?.aborted).toBe(true);
});

it("presents readable ICC alternatives and preserves legacy names", () => {
  render(
    <DeviceVideoCard
      threadId="chat"
      card={{
        ...card,
        channels: [...card.channels, "ICC-0123456789abcdee", "north"],
      }}
    />,
  );
  expect(
    screen.getAllByRole("option").map((option) => option.textContent),
  ).toEqual(["视频 1", "视频 2", "north"]);
});

it.each([
  { playbackUrl: live },
  { sourceType: "ICC", playbackUrl: live + "&other=value" },
  { sourceType: "ICC", playbackUrl: live + "&token=another" },
  { sourceType: "ICC", playbackUrl: live.replace(".m3u8", ".mp4") },
  {
    sourceType: "ICC",
    playbackUrl: live.replace("https://", "https://username@"),
  },
])("rejects invalid sources without displaying the address", async (source) => {
  rs.mocked(fetch).mockResolvedValueOnce(Response.json(source));
  render(<DeviceVideoCard threadId="chat" card={card} />);
  fireEvent.click(screen.getByRole("button", { name: "播放" }));
  expect((await screen.findByRole("alert")).textContent).toBe(
    "当前页面无法使用这个视频地址。",
  );
  expect(loadSource).not.toHaveBeenCalled();
});
