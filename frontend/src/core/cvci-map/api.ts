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

const mapData = z
  .object({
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
    config: z.object({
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
    }),
  })
  .refine((data) => Date.parse(data.from) <= Date.parse(data.until));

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
  const parsed = mapData.safeParse(await response.json());
  if (!parsed.success) throw new CvciMapRequestError("retry");
  return parsed.data;
}
