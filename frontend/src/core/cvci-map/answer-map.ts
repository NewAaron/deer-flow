import { createAmapRuntime } from "../../../vendor/cvci-map/amap-loader.js";
import { fitDisplayView } from "../../../vendor/cvci-map/amap-view.js";
import { toDisplay } from "../../../vendor/cvci-map/coordinates.js";

import type { AnswerMapData, LngLat, MapFeature, MapLayerKind } from "./api";
import {
  addTrajectoryOverlays,
  prepareTrajectoryView,
  trajectoryColor,
  waitForAmap,
  type AmapOverlay,
  type TrajectorySdk,
} from "./trajectory-map";

type Geometry = MapFeature["geometry"];
type PreparedFeature = MapFeature & { kind: MapLayerKind };
type Trajectory = NonNullable<AnswerMapData["trajectories"]>[number];
type PreparedTrajectory = Trajectory & {
  view: ReturnType<typeof prepareTrajectoryView>;
};

export const mapLayerOrder = ["trajectory", "route", "fence", "point"] as const;
export const routeColor = "#7e22ce";
export const fenceColor = "#047857";

function vertices(geometry: Geometry): LngLat[] {
  switch (geometry.type) {
    case "Point":
      return [geometry.coordinates];
    case "LineString":
      return geometry.coordinates;
    case "Polygon":
      return geometry.coordinates.flat();
  }
}

function projectGeometry(geometry: Geometry): Geometry {
  switch (geometry.type) {
    case "Point":
      return { type: "Point", coordinates: toDisplay(geometry.coordinates) };
    case "LineString":
      return {
        type: "LineString",
        coordinates: geometry.coordinates.map(toDisplay),
      };
    case "Polygon":
      return {
        type: "Polygon",
        coordinates: geometry.coordinates.map((ring) => ring.map(toDisplay)),
      };
  }
}

const kindsByGeometry = {
  Point: "point",
  LineString: "route",
  Polygon: "fence",
} as const;

export function mapLayers(
  data: AnswerMapData,
  config: NonNullable<AnswerMapData["config"]>,
) {
  const features: PreparedFeature[] = [];
  const trajectories: PreparedTrajectory[] = [];
  let unavailable = data.omittedCount;
  const [west, south, east, north] = config.validatedBounds;
  for (const feature of data.features) {
    if (
      feature.coordinateSystem === "WGS84" &&
      !vertices(feature.geometry).every(
        ([x, y]) => x >= west && x <= east && y >= south && y <= north,
      )
    ) {
      unavailable++;
      continue;
    }
    features.push({
      ...feature,
      kind: feature.kind ?? kindsByGeometry[feature.geometry.type],
      geometry:
        feature.coordinateSystem === "GCJ02"
          ? feature.geometry
          : projectGeometry(feature.geometry),
    });
  }
  for (const trajectory of data.trajectories ?? []) {
    const view = prepareTrajectoryView({
      config,
      points: trajectory.data.points,
    });
    if (view.points.length) trajectories.push({ ...trajectory, view });
    else unavailable++;
  }
  return { features, trajectories, unavailable };
}

export type MapSelection =
  | { kind: "feature"; id: string }
  | { kind: "trajectory"; id: string; index: number };

export interface AnswerMapHandle {
  setLayerVisible(layer: MapLayerKind, visible: boolean): void;
  destroy(): void;
}

type AnswerMapSdk = TrajectorySdk & {
  Polygon: new (options: Record<string, unknown>) => AmapOverlay & {
    on(type: "click", listener: () => void): void;
  };
};

export async function mountAnswerMap(
  el: HTMLElement,
  config: NonNullable<AnswerMapData["config"]>,
  { features, trajectories }: ReturnType<typeof mapLayers>,
  captions: { start: string; end: string },
  select: (selection: MapSelection) => void,
  signal: AbortSignal,
): Promise<AnswerMapHandle> {
  const positions = [
    ...features.flatMap((feature) => vertices(feature.geometry)),
    ...trajectories.flatMap((trajectory) => trajectory.view.positions),
  ];
  const first = positions[0];
  if (!first) throw new Error("Map is empty");
  const runtime = createAmapRuntime(async () => config);
  const sdk = (await runtime.load(signal)) as AnswerMapSdk;
  signal.throwIfAborted();
  const map = new sdk.Map(el, {
    center: first,
    zoom: 16,
    viewMode: "2D",
    resizeEnable: true,
    scrollWheel: false,
  });
  try {
    await waitForAmap(map, signal);
    signal.throwIfAborted();
    map.addControl(new sdk.ToolBar());
    map.addControl(new sdk.Scale());
    const overlays: Record<MapLayerKind, AmapOverlay[]> = {
      trajectory: [],
      route: [],
      fence: [],
      point: [],
    };
    for (const feature of features) {
      const shape = feature.geometry;
      const overlay =
        shape.type === "Point"
          ? new sdk.Marker({
              map,
              position: shape.coordinates,
              title: feature.label,
            })
          : shape.type === "Polygon"
            ? new sdk.Polygon({
                map,
                path: shape.coordinates,
                strokeColor: fenceColor,
                strokeWeight: 2,
                fillColor: fenceColor,
                fillOpacity: 0.2,
                zIndex: 20,
              })
            : new sdk.Polyline({
                map,
                path: shape.coordinates,
                ...(feature.kind === "trajectory"
                  ? {
                      strokeColor: trajectoryColor,
                      strokeWeight: 4,
                      zIndex: 55,
                    }
                  : {
                      strokeColor: routeColor,
                      strokeWeight: 7,
                      strokeStyle: "dashed",
                      strokeDasharray: [12, 7],
                      zIndex: 50,
                    }),
              });
      overlay.on("click", () => select({ kind: "feature", id: feature.id }));
      overlays[feature.kind].push(overlay);
    }
    for (const trajectory of trajectories) {
      overlays.trajectory.push(
        ...addTrajectoryOverlays(sdk, map, trajectory.view, captions, (index) =>
          select({ kind: "trajectory", id: trajectory.id, index }),
        ),
      );
    }
    let [west, south] = first;
    let [east, north] = first;
    for (const [x, y] of positions) {
      west = Math.min(west, x);
      south = Math.min(south, y);
      east = Math.max(east, x);
      north = Math.max(north, y);
    }
    if (west !== east || south !== north) {
      fitDisplayView(map, new sdk.Bounds([west, south], [east, north]), 16);
    }
    return {
      setLayerVisible(layer, visible) {
        for (const overlay of overlays[layer]) {
          if (visible) overlay.show();
          else overlay.hide();
        }
      },
      destroy: () => map.destroy(),
    };
  } catch (error) {
    map.destroy();
    throw error;
  }
}
