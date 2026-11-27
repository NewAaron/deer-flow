import { createAmapRuntime } from "../../../vendor/cvci-map/amap-loader.js";
import { fitDisplayView } from "../../../vendor/cvci-map/amap-view.js";
import { toDisplay } from "../../../vendor/cvci-map/coordinates.js";

import type { CvciMapData, CvciMapPoint } from "./api";

type Coordinate = [number, number];

interface TrajectoryView {
  points: CvciMapPoint[];
  positions: Coordinate[];
  paths: Coordinate[][];
}

export function prepareTrajectoryView(
  data: Pick<CvciMapData, "config" | "points">,
): TrajectoryView {
  const [west, south, east, north] = data.config.validatedBounds;
  const points: CvciMapPoint[] = [];
  const positions: Coordinate[] = [];
  const paths: Coordinate[][] = [];
  let path: Coordinate[] = [];
  for (const point of data.points) {
    const { longitude, latitude, startsSegment } = point;
    const supported =
      longitude >= west &&
      longitude <= east &&
      latitude >= south &&
      latitude <= north;
    if (startsSegment || !supported) {
      if (path.length > 1) paths.push(path);
      path = [];
    }
    if (!supported) continue;
    const position = toDisplay([longitude, latitude]);
    path.push(position);
    points.push(point);
    positions.push(position);
  }
  if (path.length > 1) paths.push(path);
  return { points, positions, paths };
}

type Clickable = {
  on(
    name: "click",
    listener: (event: { data: { index: number } }) => void,
  ): void;
};

interface MapView {
  on(name: "complete" | "error", listener: () => void): void;
  off(name: "complete" | "error", listener: () => void): void;
  addControl(control: unknown): void;
  getFitZoomAndCenterByBounds(
    bounds: unknown,
    padding: number[],
    maximum: number,
  ): [number, unknown];
  setZoomAndCenter(zoom: number, center: unknown): void;
  getZoom(): number;
  destroy(): void;
}

interface TrajectorySdk {
  Map: new (
    container: HTMLElement,
    options: Record<string, unknown>,
  ) => MapView;
  Polyline: new (options: Record<string, unknown>) => unknown;
  MassMarks: new (
    data: { lnglat: Coordinate; index: number }[],
    options: Record<string, unknown>,
  ) => Clickable & { setMap(map: MapView): void };
  Marker: new (options: Record<string, unknown>) => Clickable;
  Bounds: new (southwest: Coordinate, northeast: Coordinate) => unknown;
  Size: new (width: number, height: number) => unknown;
  Pixel: new (x: number, y: number) => unknown;
  ToolBar: new () => unknown;
  Scale: new () => unknown;
}

function dotStyle(sdk: TrajectorySdk) {
  const canvas = document.createElement("canvas");
  canvas.width = 16;
  canvas.height = 16;
  const context = canvas.getContext("2d");
  if (!context) throw new Error("Trajectory layer unavailable");
  context.beginPath();
  context.fillStyle = "#2563eb";
  context.arc(8, 8, 7, 0, Math.PI * 2);
  context.fill();
  return {
    url: canvas.toDataURL("image/png"),
    size: new sdk.Size(8, 8),
    anchor: new sdk.Pixel(4, 4),
  };
}

export interface TrajectoryMapHandle {
  fit(): void;
  destroy(): void;
}

export async function mountTrajectoryMap(
  container: HTMLElement,
  config: CvciMapData["config"],
  trajectory: TrajectoryView,
  captions: { start: string; end: string },
  select: (index: number) => void,
  signal: AbortSignal,
): Promise<TrajectoryMapHandle> {
  const first = trajectory.positions[0];
  if (!first) throw new Error("Trajectory is empty");
  const runtime = createAmapRuntime(() => Promise.resolve(config));
  const sdk = (await runtime.load(signal)) as TrajectorySdk;
  signal.throwIfAborted();

  const map = new sdk.Map(container, {
    center: first,
    zoom: 16,
    viewMode: "2D",
    resizeEnable: true,
    scrollWheel: false,
  });
  let destroyed = false;
  const destroy = () => {
    if (destroyed) return;
    destroyed = true;
    map.destroy();
  };
  let [west, south] = first;
  let [east, north] = first;
  for (const [longitude, latitude] of trajectory.positions) {
    west = Math.min(west, longitude);
    south = Math.min(south, latitude);
    east = Math.max(east, longitude);
    north = Math.max(north, latitude);
  }
  const fit = () => {
    if (destroyed) return;
    if (west === east && south === north) {
      map.setZoomAndCenter(16, first);
    } else {
      fitDisplayView(map, new sdk.Bounds([west, south], [east, north]), 16);
    }
  };

  try {
    await new Promise<void>((resolve, reject) => {
      const cleanup = () => {
        clearTimeout(timeout);
        map.off("complete", complete);
        map.off("error", fail);
        signal.removeEventListener("abort", abort);
      };
      const complete = () => {
        cleanup();
        resolve();
      };
      const fail = () => {
        cleanup();
        reject(new Error("Map unavailable"));
      };
      const abort = () => {
        cleanup();
        reject(new DOMException("Aborted", "AbortError"));
      };
      const timeout = setTimeout(fail, 20_000);
      map.on("complete", complete);
      map.on("error", fail);
      signal.addEventListener("abort", abort, { once: true });
    });
    signal.throwIfAborted();
    map.addControl(new sdk.ToolBar());
    map.addControl(new sdk.Scale());
    if (trajectory.paths.length) {
      new sdk.Polyline({
        map,
        path: trajectory.paths,
        strokeColor: "#2563eb",
        strokeWeight: 4,
        strokeOpacity: 0.9,
        lineJoin: "round",
      });
    }
    const dots = new sdk.MassMarks(
      trajectory.positions.map((lnglat, index) => ({ lnglat, index })),
      { style: dotStyle(sdk), zIndex: 80, cursor: "pointer" },
    );
    dots.on("click", (event) => {
      const index = event.data.index;
      if (Number.isInteger(index) && trajectory.points[index]) select(index);
    });
    dots.setMap(map);
    new sdk.Marker({ map, position: first, title: captions.start }).on(
      "click",
      () => select(0),
    );
    const lastIndex = trajectory.positions.length - 1;
    const last = trajectory.positions[lastIndex];
    if (last && lastIndex > 0) {
      new sdk.Marker({ map, position: last, title: captions.end }).on(
        "click",
        () => select(lastIndex),
      );
    }
    fit();
    return { fit, destroy };
  } catch (error) {
    destroy();
    throw error;
  }
}
