import { afterEach, beforeEach, expect, it, rs } from "@rstest/core";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
} from "@testing-library/react";

import { AnswerMapCard } from "@/components/workspace/messages/answer-map-card";
import { fetch } from "@/core/api/fetcher";
import type { AnswerMapData } from "@/core/cvci-map/api";
import { I18nContext } from "@/core/i18n/context";
import { enUS } from "@/core/i18n/locales/en-US";

rs.mock("@/core/api/fetcher", () => ({ fetch: rs.fn() }));
rs.mock("@/core/dom/render-activity", () => ({
  useRenderActivity: () => true,
}));

class Overlay {
  show = rs.fn();
  hide = rs.fn();
  on =
    rs.fn<
      (
        type: string,
        callback: (event: { data: { index: number } }) => void,
      ) => void
    >();

  constructor(readonly options: Record<string, unknown>) {}
}

const markers: Overlay[] = [];
const lines: Overlay[] = [];
const fences: Overlay[] = [];
class MassMarks extends Overlay {
  setMap = rs.fn();

  constructor(
    readonly positions: unknown[],
    options: Record<string, unknown>,
  ) {
    super(options);
    dots.push(this);
  }
}
const dots: MassMarks[] = [];

let mapFailures = 0;
const maps: Amap[] = [];
class Amap {
  private failed = mapFailures-- > 0;
  destroy = rs.fn();
  addControl = rs.fn();
  off = rs.fn();
  setZoomAndCenter = rs.fn();
  getFitZoomAndCenterByBounds = rs.fn(() => [13, [120, 30]]);

  constructor() {
    maps.push(this);
  }

  on(name: string, callback: () => void) {
    if (name === (this.failed ? "error" : "complete")) queueMicrotask(callback);
  }
}

function overlayType(overlays: Overlay[]) {
  return class extends Overlay {
    constructor(options: Record<string, unknown>) {
      super(options);
      overlays.push(this);
    }
  };
}

const cardId = "11111111-2222-4333-8444-555555555555";
const card = (
  <I18nContext.Provider
    value={{ locale: "en-US", setLocale: () => undefined, t: enUS }}
  >
    <AnswerMapCard threadId="test" mapId={cardId} />
  </I18nContext.Provider>
);
const config: NonNullable<AnswerMapData["config"]> = {
  available: true,
  provider: "AMAP",
  browserKey: "1".repeat(32),
  securityProxyPath: "/_AMapService",
  validatedBounds: [118, 27, 123, 31.5],
};
const features: AnswerMapData["features"] = [
  {
    id: "checkpoint",
    label: "East checkpoint",
    coordinateSystem: "WGS84",
    geometry: { type: "Point", coordinates: [120, 30] },
    eventTime: "2025-01-05T14:07:24+08:00",
    status: "LAST_KNOWN",
  },
  {
    id: "route",
    label: "Approved route",
    kind: "route",
    coordinateSystem: "WGS84",
    geometry: {
      type: "LineString",
      coordinates: [
        [120, 30],
        [120.1, 30.1],
      ],
    },
  },
  {
    id: "fence",
    label: "Site A",
    kind: "fence",
    coordinateSystem: "WGS84",
    geometry: {
      type: "Polygon",
      coordinates: [
        [
          [120, 30],
          [120, 30.2],
          [120.2, 30.2],
          [120, 30],
        ],
      ],
    },
  },
];
const trajectories: NonNullable<AnswerMapData["trajectories"]> = [
  {
    id: "vehicle",
    label: "Vehicle A",
    data: {
      schemaVersion: 1,
      plateNumber: "Vehicle A",
      from: "2025-01-05T00:00:00+08:00",
      until: "2025-01-06T00:00:00+08:00",
      queryAt: "2025-01-06T08:00:00+08:00",
      coordinateSystem: "WGS84",
      rawPointCount: 4,
      validPointCount: 4,
      segmentCount: 2,
      pointsTruncated: false,
      points: Array.from({ length: 4 }, (_, index) => ({
        longitude: 120 + index * 0.01,
        latitude: 30 + index * 0.01,
        eventTime: `2025-01-05T14:07:2${index}+08:00`,
        speedKmh: 45 + index,
        startsSegment: index % 2 === 0,
      })),
    },
  },
];

beforeEach(() => {
  Object.defineProperty(window, "AMap", {
    configurable: true,
    value: {
      Map: Amap,
      Marker: overlayType(markers),
      Polygon: overlayType(fences),
      Polyline: overlayType(lines),
      MassMarks,
      Bounds: class {},
      Size: class {},
      Pixel: class {},
      ToolBar: class {},
      Scale: class {},
    },
  });
});

afterEach(() => {
  cleanup();
  rs.mocked(fetch).mockReset();
  rs.restoreAllMocks();
  Reflect.deleteProperty(window, "AMap");
  maps.length = markers.length = fences.length = lines.length = dots.length = 0;
  mapFailures = 0;
});

it("shows a single AMap with four independently toggleable overlays and preserves trajectory segments and observations", async () => {
  rs.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({
    beginPath: () => undefined,
    arc: () => undefined,
    fill: () => undefined,
  } as unknown as CanvasRenderingContext2D);
  rs.spyOn(HTMLCanvasElement.prototype, "toDataURL").mockReturnValue(
    "data:image/png;base64,",
  );
  rs.mocked(fetch).mockResolvedValue(
    Response.json({
      schemaVersion: 2,
      omittedCount: 1,
      config,
      features,
      trajectories,
    }),
  );

  const view = render(card);
  const toggleRoute = await screen.findByRole("button", { name: "Route" });
  expect(maps).toHaveLength(1);
  expect(markers).toHaveLength(3);
  expect(markers[0]!.options.title).toBe("East checkpoint");
  expect(fences).toHaveLength(1);
  expect(lines).toHaveLength(2);
  expect(dots[0]!.positions).toHaveLength(4);
  expect(lines[0]!.options).toMatchObject({
    strokeStyle: "dashed",
    strokeColor: "#7e22ce",
  });
  expect(lines[1]!.options).toMatchObject({
    strokeColor: "#2563eb",
    path: [
      [expect.any(Array), expect.any(Array)],
      [expect.any(Array), expect.any(Array)],
    ],
  });

  fireEvent.click(toggleRoute);
  expect(toggleRoute.getAttribute("aria-pressed")).toBe("false");
  expect(lines[0]!.hide).toHaveBeenCalledOnce();
  expect(lines[1]!.hide).not.toHaveBeenCalled();
  fireEvent.click(toggleRoute);
  expect(lines[0]!.show).toHaveBeenCalledOnce();
  fireEvent.click(screen.getByRole("button", { name: "Geofence" }));
  expect(fences[0]!.hide).toHaveBeenCalledOnce();
  fireEvent.click(screen.getByRole("button", { name: "Locations" }));
  expect(markers[0]!.hide).toHaveBeenCalledOnce();
  expect(markers[1]!.hide).not.toHaveBeenCalled();

  act(() => dots[0]!.on.mock.calls[0]![1]({ data: { index: 1 } }));
  expect(screen.getByText(/Speed 46 km\/h/)).toBeTruthy();
  expect(
    view.container.querySelector('time[datetime="2025-01-05T14:07:21+08:00"]'),
  ).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Next point" }));
  expect(screen.getByText(/Speed 47 km\/h/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Vehicle trajectory" }));
  expect(dots[0]!.hide).toHaveBeenCalledOnce();
  expect(screen.queryByText(/Speed 47/)).toBeNull();

  expect(screen.getByText(/1 map feature/)).toBeTruthy();
  expect(maps).toHaveLength(1);
  view.unmount();
  expect(maps[0]!.destroy).toHaveBeenCalledOnce();
});

it("reports loading failure and retries AMap without rendering a fallback map", async () => {
  mapFailures = 1;
  rs.mocked(fetch).mockResolvedValue(
    Response.json({ schemaVersion: 2, omittedCount: 0, config, features }),
  );
  render(card);
  expect(await screen.findByText(/AMap could not load/)).toBeTruthy();
  expect(screen.queryByRole("img")).toBeNull();
  expect(maps[0]!.destroy).toHaveBeenCalledOnce();

  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(await screen.findByRole("button", { name: "Route" })).toBeTruthy();
  expect(maps).toHaveLength(2);
});

it("reports unavailable AMap configuration without drawing a fallback", async () => {
  rs.mocked(fetch).mockResolvedValue(
    Response.json({
      schemaVersion: 2,
      omittedCount: 0,
      config: null,
      features,
    }),
  );
  render(card);
  expect(
    await screen.findByText(/AMap configuration is unavailable/),
  ).toBeTruthy();
  expect(screen.getByRole("button", { name: "Retry" })).toBeTruthy();
  expect(screen.queryByRole("img")).toBeNull();
  expect(maps).toHaveLength(0);
});

it("does not reconstruct inaccessible business locations from the message", async () => {
  rs.mocked(fetch).mockResolvedValue(Response.json({}, { status: 403 }));
  render(card);
  expect(await screen.findByText(/do not have access/)).toBeTruthy();
  expect(screen.queryByRole("img")).toBeNull();
  expect(maps).toHaveLength(0);
});
