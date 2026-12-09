import { z } from "zod";

import { fetch as fetchWithAuth } from "@/core/api/fetcher";

const time = z.iso.datetime({ offset: true });
const count = z.number().int().nonnegative();
const point = z.object({
  longitude: z.number().min(-180).max(180),
  latitude: z.number().min(-90).max(90),
  eventTime: time,
  speedKmh: z.number().nullable(),
  startsSegment: z.boolean(),
});

const mapConfig = z.object({
  available: z.literal(true),
  provider: z.literal("AMAP"),
  browserKey: z.string().regex(/^[a-f\d]{32}$/i),
  securityProxyPath: z.literal("/_AMapService"),
  validatedBounds: z.tuple([
    z.literal(118),
    z.literal(27),
    z.literal(123),
    z.literal(31.5),
  ]),
});
const lngLat = z.tuple([
  z.number().min(-180).max(180),
  z.number().min(-90).max(90),
]);
const geometry = z.discriminatedUnion("type", [
  z.object({ type: z.literal("Point"), coordinates: lngLat }),
  z.object({
    type: z.literal("LineString"),
    coordinates: z.array(lngLat).min(2),
  }),
  z.object({
    type: z.literal("Polygon"),
    coordinates: z.array(z.array(lngLat).min(4)).min(1),
  }),
]);
const trajectoryData = z.object({
  schemaVersion: z.literal(1),
  plateNumber: z.string().max(128),
  from: time,
  until: time,
  queryAt: time,
  coordinateSystem: z.literal("WGS84"),
  rawPointCount: count,
  validPointCount: count,
  segmentCount: count,
  pointsTruncated: z.boolean(),
  points: z.array(point).max(20_000),
});
const hasOrderedTimeRange = (data: { from: string; until: string }) =>
  Date.parse(data.from) <= Date.parse(data.until);
const layerKind = z.enum(["trajectory", "route", "fence", "point"]);
const answerMapData = z.object({
  schemaVersion: z.literal(2),
  features: z.array(
    z.object({
      id: z.string().min(1),
      label: z.string(),
      kind: layerKind.optional(),
      coordinateSystem: z.enum(["WGS84", "GCJ02"]),
      geometry,
      eventTime: time.nullish(),
      status: z.string().nullish(),
    }),
  ),
  trajectories: z
    .array(
      z.object({
        id: z.string().min(1),
        label: z.string(),
        data: trajectoryData.refine(hasOrderedTimeRange),
      }),
    )
    .optional(),
  omittedCount: count,
  config: mapConfig.nullable(),
});
export type AnswerMapData = z.infer<typeof answerMapData>;
export type MapLayerKind = z.infer<typeof layerKind>;
export type MapFeature = AnswerMapData["features"][number];
export type LngLat = z.infer<typeof lngLat>;

const mapData = trajectoryData
  .extend({ config: mapConfig })
  .refine(hasOrderedTimeRange);

export type CvciMapData = z.infer<typeof mapData>;
export type CvciMapPoint = z.infer<typeof point>;

export class CvciMapRequestError extends Error {
  constructor(readonly kind: "changed" | "denied" | "unavailable" | "retry") {
    super(kind);
  }
}

export async function fetchCvciMap(
  threadId: string,
  mapId: string,
  signal: AbortSignal,
): Promise<CvciMapData> {
  return fetchMap(threadId, mapId, signal, mapData);
}

export function fetchAnswerMap(
  threadId: string,
  mapId: string,
  signal: AbortSignal,
) {
  return fetchMap(threadId, mapId, signal, answerMapData);
}

async function fetchMap<T>(
  threadId: string,
  mapId: string,
  signal: AbortSignal,
  schema: z.ZodType<T>,
): Promise<T> {
  const url = `/api/threads/${encodeURIComponent(threadId)}/maps/${encodeURIComponent(mapId)}`;
  const init: RequestInit = { cache: "no-store", signal };
  let response = await fetchWithAuth(url, init);
  if (response.status === 404) {
    // A live tool message can reach the browser before its checkpoint is readable.
    await new Promise<void>((resolve) => setTimeout(resolve, 350));
    signal.throwIfAborted();
    response = await fetchWithAuth(url, init);
  }
  if (response.status === 409) throw new CvciMapRequestError("changed");
  if (response.status === 401 || response.status === 403)
    throw new CvciMapRequestError("denied");
  if (response.status === 404) throw new CvciMapRequestError("unavailable");
  if (!response.ok) throw new CvciMapRequestError("retry");
  const parsed = schema.safeParse(await response.json());
  if (!parsed.success) throw new CvciMapRequestError("retry");
  return parsed.data;
}
