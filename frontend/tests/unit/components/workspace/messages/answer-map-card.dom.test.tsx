import { afterEach, expect, it, rs } from "@rstest/core";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import { AnswerMapCard } from "@/components/workspace/messages/answer-map-card";
import { fetch } from "@/core/api/fetcher";
import { I18nContext } from "@/core/i18n/context";
import { enUS } from "@/core/i18n/locales/en-US";

rs.mock("@/core/api/fetcher", () => ({ fetch: rs.fn() }));
rs.mock("@/core/dom/render-activity", () => ({
  useRenderActivity: () => true,
}));
const cardId = "11111111-2222-4333-8444-555555555555";
const card = (
  <I18nContext.Provider
    value={{ locale: "en-US", setLocale: () => undefined, t: enUS }}
  >
    <AnswerMapCard threadId="test" mapId={cardId} />
  </I18nContext.Provider>
);
afterEach(() => {
  cleanup();
  rs.mocked(fetch).mockReset();
});
it("draws independent points, a line and a polygon onto the local basemap and shows the selected observation", async () => {
  const shapes = [
    { type: "Point", coordinates: [-0.1278, 51.5074] },
    { type: "Point", coordinates: [-3.7, 40.4] },
    {
      type: "LineString",
      coordinates: [
        [0, 45],
        [1, 46],
      ],
    },
    {
      type: "Polygon",
      coordinates: [
        [
          [0, 44],
          [1, 45],
          [1, 44],
          [0, 44],
        ],
      ],
    },
  ];
  rs.mocked(fetch).mockResolvedValue(
    Response.json({
      schemaVersion: 2,
      omittedCount: 1,
      config: null,
      features: shapes.map((geometry, i) => ({
        id: `id${i}`,
        label: `Location ${i}`,
        coordinateSystem: "WGS84",
        geometry,
        ...(i === 1
          ? { status: "LAST_KNOWN", eventTime: "2025-01-05T14:07:24+08:00" }
          : {}),
      })),
    }),
  );
  render(card);
  const svg = await screen.findByRole("img", { name: /Natural Earth/ });
  expect(svg.querySelector("image")?.getAttribute("href")).toBe(
    "/cvci/natural-earth-land.svg",
  );
  expect(svg.querySelectorAll("circle")).toHaveLength(2);
  expect(svg.querySelectorAll("path")).toHaveLength(2);
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "id1" } });
  expect(screen.getByText("Last known location")).toBeTruthy();
  expect(screen.getByText(/-3\.700000, 40\.400000/)).toBeTruthy();
  expect(screen.getByText(/1 additional/)).toBeTruthy();
});
it("does not reconstruct inaccessible business locations from the message", async () => {
  rs.mocked(fetch).mockResolvedValue(Response.json({}, { status: 403 }));
  render(card);
  expect(await screen.findByText(/do not have access/)).toBeTruthy();
  expect(screen.queryByRole("img")).toBeNull();
});
it("retains native coordinates and explains why an unverified inverse cannot draw them on the world basemap", async () => {
  rs.mocked(fetch).mockResolvedValue(
    Response.json({
      schemaVersion: 2,
      omittedCount: 0,
      config: null,
      features: [
        {
          id: "native",
          label: "Outside local conversion area",
          coordinateSystem: "GCJ02",
          geometry: { type: "Point", coordinates: [116.4, 39.9] },
        },
      ],
    }),
  );
  render(card);
  expect(await screen.findByText(/cannot reliably transform/)).toBeTruthy();
  expect(screen.getByText(/116\.400000, 39\.900000/)).toBeTruthy();
  expect(screen.queryByRole("img")).toBeNull();
});
