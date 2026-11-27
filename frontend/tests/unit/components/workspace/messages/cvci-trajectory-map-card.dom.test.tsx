import { afterEach, describe, expect, it, rs } from "@rstest/core";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";

import { CvciTrajectoryMapCard } from "@/components/workspace/messages/cvci-trajectory-map-card";
import { fetch } from "@/core/api/fetcher";
import type { CvciMapData } from "@/core/cvci-map/api";
import type { mountTrajectoryMap } from "@/core/cvci-map/trajectory-map";
import { I18nContext } from "@/core/i18n/context";
import { enUS } from "@/core/i18n/locales/en-US";

rs.mock("@/core/api/fetcher", () => ({ fetch: rs.fn() }));
rs.mock("@/core/dom/render-activity", () => ({
  useRenderActivity: () => true,
}));
const mocks = rs.hoisted(() => ({
  mount: rs.fn<typeof mountTrajectoryMap>(),
}));
rs.mock("@/core/cvci-map/trajectory-map", () => ({
  prepareTrajectoryView: (data: CvciMapData) => ({ points: data.points }),
  mountTrajectoryMap: mocks.mount,
}));

const mapId = "5e57bfa0-5404-4730-8a75-41120fd5f556";
const data = {
  schemaVersion: 1,
  plateNumber: "浙A12345",
  from: "2026-10-19T03:00:00.000001Z",
  until: "2026-10-19T05:00:00Z",
  queryAt: "2026-10-19T06:00:00Z",
  coordinateSystem: "WGS84",
  rawPointCount: 2,
  validPointCount: 1,
  segmentCount: 1,
  pointsTruncated: false,
  points: [
    {
      longitude: 119.23,
      latitude: 29.141,
      eventTime: "2026-10-19T04:00:00Z",
      speedKmh: 17,
      startsSegment: true,
    },
  ],
  config: {
    available: true,
    provider: "AMAP",
    browserKey: "0".repeat(32),
    securityProxyPath: "/_AMapService",
    validatedBounds: [118, 27, 123, 31.5],
  },
} satisfies CvciMapData;

function cardElement(waitForResult = false) {
  return (
    <I18nContext.Provider
      value={{ locale: "en-US", setLocale: () => undefined, t: enUS }}
    >
      <CvciTrajectoryMapCard
        threadId="thread / 1"
        mapId={mapId}
        waitForResult={waitForResult}
      />
    </I18nContext.Provider>
  );
}

afterEach(() => {
  cleanup();
  rs.mocked(fetch).mockReset();
  mocks.mount.mockReset();
});

describe("CVCI trajectory map card", () => {
  it("loads protected data, shows real point counts and details, and destroys the map on unmount", async () => {
    const fit = rs.fn();
    const destroy = rs.fn();
    rs.mocked(fetch).mockResolvedValueOnce(Response.json(data));
    mocks.mount.mockImplementation(
      (_element, _config, _view, _labels, select) => {
        select(0);
        return Promise.resolve({ fit, destroy });
      },
    );
    const card = render(cardElement(true));
    expect(fetch).not.toHaveBeenCalled();
    card.rerender(cardElement());
    const fitButton = await screen.findByRole("button", {
      name: "Fit trajectory",
    });
    expect(fetch).toHaveBeenCalledWith(
      `/api/threads/thread%20%2F%201/maps/${mapId}`,
      { cache: "no-store", signal: expect.any(AbortSignal) },
    );
    expect(
      screen.getByText("1 shown · 1 valid of 2 recorded points · 1 segment"),
    ).toBeTruthy();
    expect(screen.getByText("Speed 17 km/h")).toBeTruthy();
    fireEvent.click(fitButton);
    expect(fit).toHaveBeenCalledOnce();
    card.unmount();
    expect(destroy).toHaveBeenCalledOnce();
  });

  it("shows a retryable read failure followed by a changed-evidence result without mounting a map", async () => {
    rs.mocked(fetch)
      .mockResolvedValueOnce(new Response(null, { status: 503 }))
      .mockResolvedValueOnce(new Response(null, { status: 409 }));
    render(cardElement());
    fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
    await waitFor(() =>
      expect(screen.getByRole("status").textContent).toContain(
        "original trajectory has changed",
      ),
    );
    expect(screen.queryByText("浙A12345")).toBeNull();
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
    expect(mocks.mount).not.toHaveBeenCalled();
  });
});
