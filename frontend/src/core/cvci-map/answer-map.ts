import { createAmapRuntime } from "../../../vendor/cvci-map/amap-loader.js";
import {
  toBusiness,
  toDisplay,
  VALIDATED_ENVELOPE,
} from "../../../vendor/cvci-map/coordinates.js";

import type { AnswerMapData, LngLat, MapFeature } from "./api";

type Geometry = MapFeature["geometry"];
export function vertices(g: Geometry): LngLat[] {
  switch (g.type) {
    case "Point":
      return [g.coordinates];
    case "LineString":
      return g.coordinates;
    case "Polygon":
      return g.coordinates.flat();
  }
}

export function mapGeometry(
  g: Geometry,
  convert: (point: LngLat) => LngLat,
): Geometry {
  switch (g.type) {
    case "Point":
      return { type: "Point", coordinates: convert(g.coordinates) };
    case "LineString":
      return { type: "LineString", coordinates: g.coordinates.map(convert) };
    case "Polygon":
      return {
        type: "Polygon",
        coordinates: g.coordinates.map((ring) => ring.map(convert)),
      };
  }
}

export function mapLayers(data: AnswerMapData, useAmap: boolean) {
  const amap: MapFeature[] = [],
    world: MapFeature[] = [];
  let unavailable = data.omittedCount;
  const [w, s, e, n] = VALIDATED_ENVELOPE;
  for (const f of data.features) {
    const regional = vertices(f.geometry).every(
      ([x, y]) => x >= w && x <= e && y >= s && y <= n,
    );
    if (
      useAmap &&
      data.config &&
      (f.coordinateSystem === "GCJ02" || regional)
    ) {
      amap.push(
        f.coordinateSystem === "GCJ02"
          ? f
          : { ...f, geometry: mapGeometry(f.geometry, toDisplay) },
      );
    } else if (f.coordinateSystem === "WGS84") {
      world.push(f);
    } else {
      // The inverse transform validates its own WGS84 result. Outside its
      // supported area showing the original GCJ02 values on WGS84 is incorrect.
      try {
        world.push({
          ...f,
          geometry: mapGeometry(f.geometry, toBusiness),
          coordinateSystem: "WGS84",
        });
      } catch {
        unavailable++;
      }
    }
  }
  return { amap, world, unavailable };
}

export function worldViewport(features: MapFeature[]) {
  const points = features.flatMap((f) => vertices(f.geometry));
  const xs = points.map((p) => (p[0] + 360) % 360).sort((a, b) => a - b);
  let start = 0,
    gap = -1,
    ymin = 90,
    ymax = -90;
  for (let i = 0; i < xs.length; i++) {
    const x = xs[i]!,
      next = xs[(i + 1) % xs.length]! + (i === xs.length - 1 ? 360 : 0);
    if (next - x > gap) {
      gap = next - x;
      start = next % 360;
    }
  }
  const extent = 360 - gap;
  const center = ((start + extent / 2 + 180) % 360) - 180;
  for (const [, lat] of points) {
    ymin = Math.min(ymin, lat);
    ymax = Math.max(ymax, lat);
  }
  const width = Math.min(360, Math.max(45, extent * 1.2, (ymax - ymin) * 2.4));
  const height = width / 2;
  const cy = Math.min(
    180 - height / 2,
    Math.max(height / 2, 90 - (ymin + ymax) / 2),
  );
  const project = ([x, y]: LngLat): LngLat => [
    center + 180 + ((x - center + 540) % 360) - 180,
    90 - y,
  ];
  return {
    project,
    width,
    viewBox: `${center + 180 - width / 2} ${cy - height / 2} ${width} ${height}`,
  };
}

type Overlay = { on(type: "click", listener: () => void): void };
type MapInstance = {
  on(type: "complete" | "error", listener: () => void): void;
  off(type: "complete" | "error", listener: () => void): void;
  setFitView(
    overlays: Overlay[],
    immediately: boolean,
    padding: number[],
    maxZoom: number,
  ): void;
  destroy(): void;
};
type SDK = {
  Map: new (el: HTMLElement, config: object) => MapInstance;
} & Record<"Marker" | "Polyline" | "Polygon", new (options: object) => Overlay>;

export async function mountAnswerMap(
  el: HTMLElement,
  config: NonNullable<AnswerMapData["config"]>,
  features: MapFeature[],
  select: (id: string) => void,
  signal: AbortSignal,
) {
  const runtime = createAmapRuntime(async () => config);
  const sdk = (await runtime.load(signal)) as SDK;
  signal.throwIfAborted();
  const map = new sdk.Map(el, {
    center: vertices(features[0]!.geometry)[0],
    zoom: 15,
    viewMode: "2D",
    scrollWheel: false,
  });
  try {
    await new Promise<void>((resolve, reject) => {
      const cleanup = () => {
        clearTimeout(timer);
        map.off("complete", ready);
        map.off("error", fail);
        signal.removeEventListener("abort", abort);
      };
      const ready = () => {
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
      const timer = setTimeout(fail, 20_000);
      map.on("complete", ready);
      map.on("error", fail);
      signal.addEventListener("abort", abort, { once: true });
    });
    signal.throwIfAborted();
    const overlays = features.map((f) => {
      const g = f.geometry;
      const opts = { map, strokeColor: "#1d4ed8", strokeWeight: 4 };
      const overlay =
        g.type === "Point"
          ? new sdk.Marker({ map, position: g.coordinates })
          : g.type === "LineString"
            ? new sdk.Polyline({ ...opts, path: g.coordinates })
            : new sdk.Polygon({
                ...opts,
                path: g.coordinates,
                fillColor: "#2563eb",
                fillOpacity: 0.23,
              });
      overlay.on("click", () => select(f.id));
      return overlay;
    });
    map.setFitView(overlays, true, [32, 32, 32, 32], 16);
    return () => map.destroy();
  } catch (e) {
    map.destroy();
    throw e;
  }
}
