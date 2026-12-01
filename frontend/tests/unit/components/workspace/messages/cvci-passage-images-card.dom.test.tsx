import { afterEach, expect, it, rs } from "@rstest/core";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import { CvciPassageImagesCard } from "@/components/workspace/messages/cvci-passage-images-card";
import { fetch } from "@/core/api/fetcher";
import type { CvciPassageImages } from "@/core/cvci-passage-images/tool-result";
import { I18nContext } from "@/core/i18n/context";
import { zhCN } from "@/core/i18n/locales/zh-CN";

rs.mock("@/core/api/fetcher", () => ({ fetch: rs.fn() }));

const passage = {
  version: 1,
  cardId: "9d574ceb-c042-46df-9863-5a47060ef1f9",
  checkpointName: "测试卡口",
  occurredAt: "2026-10-08T00:00:00Z",
  images: [
    { imageType: "OVERVIEW", storageType: "LOCAL" },
    { imageType: "CLOSE_UP", storageType: "LINK" },
  ],
} satisfies CvciPassageImages;

const path = `/api/threads/sample/passage-images/${passage.cardId}`;

function card(waitForResult: boolean) {
  return (
    <I18nContext.Provider
      value={{ locale: "zh-CN", setLocale: () => undefined, t: zhCN }}
    >
      <CvciPassageImagesCard
        threadId="sample"
        passage={passage}
        waitForResult={waitForResult}
      />
    </I18nContext.Provider>
  );
}

afterEach(() => {
  cleanup();
  rs.mocked(fetch).mockReset();
  rs.restoreAllMocks();
});

it("loads the default local photo and requires an explicit action to display an external photo", async () => {
  rs.mocked(fetch)
    .mockResolvedValueOnce(
      new Response("test", { headers: { "Content-Type": "image/jpeg" } }),
    )
    .mockResolvedValueOnce(
      Response.json({
        storageType: "LINK",
        url: "https://media.example.invalid/close.jpg",
      }),
    );
  rs.spyOn(URL, "createObjectURL").mockReturnValue("blob:passage");
  const revoke = rs
    .spyOn(URL, "revokeObjectURL")
    .mockImplementation(() => undefined);
  const result = render(card(true));
  expect(fetch).not.toHaveBeenCalled();

  result.rerender(card(false));
  expect(
    (await screen.findByRole("img", { name: "抓拍图" })).getAttribute("src"),
  ).toBe("blob:passage");
  expect(fetch).toHaveBeenNthCalledWith(1, `${path}/OVERVIEW`, {
    cache: "no-store",
    redirect: "error",
    signal: expect.any(AbortSignal),
  });

  fireEvent.click(screen.getByRole("button", { name: "车牌照" }));
  expect(screen.getByText("此记录暂无这类图片，或图片已移除。")).toBeTruthy();
  expect(revoke).toHaveBeenCalledWith("blob:passage");
  fireEvent.click(screen.getByRole("button", { name: "近景图" }));
  expect(fetch).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", { name: "加载链接图片" }));
  const linked = await screen.findByRole("img", { name: "近景图" });
  expect(linked.getAttribute("src")).toBe(
    "https://media.example.invalid/close.jpg",
  );
  expect(linked.getAttribute("referrerpolicy")).toBe("no-referrer");
  fireEvent.error(linked);
  expect(screen.getByText("链接图片加载失败，链接可能已失效。")).toBeTruthy();
  expect(screen.getByRole("button", { name: "重试" })).toBeTruthy();
});
