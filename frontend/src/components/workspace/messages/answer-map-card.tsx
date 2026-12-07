"use client";

import { useEffect, useMemo, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import {
  mapLayers,
  mountAnswerMap,
  worldViewport,
} from "@/core/cvci-map/answer-map";
import {
  CvciMapRequestError,
  fetchAnswerMap,
  type AnswerMapData,
  type MapFeature,
  type LngLat,
} from "@/core/cvci-map/api";
import { useRenderActivity } from "@/core/dom/render-activity";
import { useI18n } from "@/core/i18n/hooks";

function WorldMap({
  features,
  select,
}: {
  features: MapFeature[];
  select: (id: string) => void;
}) {
  const { t } = useI18n();
  const [full, setFull] = useState(false);
  const view = useMemo(() => worldViewport(features), [features]);
  const project = full
    ? ([x, y]: LngLat): LngLat => [x + 180, 90 - y]
    : view.project;
  const path = (line: LngLat[]) =>
    line.map((p, i) => `${i ? "L" : "M"}${project(p).join(",")}`).join(" ");
  const radius = (full ? 360 : view.width) / 130;
  return (
    <figure className="grid gap-1">
      <svg
        viewBox={full ? "0 0 360 180" : view.viewBox}
        className="block w-full overflow-hidden rounded-md bg-[#e4f2fa]"
        role="img"
        aria-label={t.cvciMap.world}
      >
        {[-360, 0, 360].map((x) => (
          <image
            key={x}
            x={x}
            y={0}
            width={360}
            height={180}
            href="/cvci/natural-earth-land.svg"
          />
        ))}
        {features.map((f) => {
          const g = f.geometry;
          return (
            <g
              key={f.id}
              onClick={() => select(f.id)}
              className="cursor-pointer"
            >
              <title>{f.label}</title>
              {g.type === "Point" ? (
                <circle
                  cx={project(g.coordinates)[0]}
                  cy={project(g.coordinates)[1]}
                  r={radius}
                  fill="#b91c1c"
                  stroke="white"
                  strokeWidth={1.5}
                  vectorEffect="non-scaling-stroke"
                />
              ) : (
                <path
                  d={
                    g.type === "LineString"
                      ? path(g.coordinates)
                      : g.coordinates.map((r) => path(r) + "Z").join(" ")
                  }
                  fill={g.type === "Polygon" ? "#2563eb" : "none"}
                  fillOpacity={0.24}
                  fillRule="evenodd"
                  stroke="#1e40af"
                  strokeWidth={3}
                  strokeLinejoin="round"
                  vectorEffect="non-scaling-stroke"
                />
              )}
            </g>
          );
        })}
      </svg>
      <figcaption className="flex items-center justify-between gap-2">
        <span>{t.cvciMap.world}</span>
        <Button size="sm" variant="outline" onClick={() => setFull(!full)}>
          {full ? t.cvciMap.detail : t.cvciMap.overview}
        </Button>
      </figcaption>
    </figure>
  );
}

export function AnswerMapView({ data }: { data: AnswerMapData }) {
  const { t, locale } = useI18n();
  const [failed, setFailed] = useState(false);
  const [selected, setSelected] = useState<string | null>(null);
  const local = useRef<HTMLDivElement>(null);
  const layers = useMemo(() => mapLayers(data, !failed), [data, failed]);
  useEffect(() => {
    if (!local.current || !data.config || !layers.amap.length) return;
    const request = new AbortController();
    let destroy: (() => void) | undefined;
    void mountAnswerMap(
      local.current,
      data.config,
      layers.amap,
      setSelected,
      request.signal,
    )
      .then((dispose) => {
        if (request.signal.aborted) dispose();
        else destroy = dispose;
      })
      .catch(() => {
        if (!request.signal.aborted) setFailed(true);
      });
    return () => {
      request.abort();
      destroy?.();
    };
  }, [data.config, layers.amap]);
  const displayed = useMemo(
    () => new Set([...layers.amap, ...layers.world].map((f) => f.id)),
    [layers],
  );
  const options = data.features;
  const chosen = options.find((f) => f.id === selected) ?? options[0];
  return (
    <div className="grid gap-2">
      {layers.amap.length > 0 && (
        <div
          ref={local}
          role="region"
          aria-label={t.cvciMap.answerTitle}
          className="h-64 w-full rounded-md border sm:h-80"
        />
      )}
      {layers.world.length > 0 && (
        <WorldMap features={layers.world} select={setSelected} />
      )}
      {chosen && (
        <div className="flex flex-wrap items-center gap-2 tabular-nums">
          <select
            className="text-foreground bg-background max-w-full rounded border p-1"
            aria-label={t.cvciMap.answerTitle}
            value={chosen.id}
            onChange={(e) => setSelected(e.target.value)}
          >
            {options.map((f) => (
              <option key={f.id} value={f.id}>
                {f.label}
              </option>
            ))}
          </select>
          {chosen.geometry.type === "Point" && (
            <span>
              {chosen.geometry.coordinates.map((x) => x.toFixed(6)).join(", ")}{" "}
              ({chosen.coordinateSystem})
            </span>
          )}
          {chosen.status && (
            <span>
              {chosen.status === "LAST_KNOWN"
                ? t.cvciMap.lastKnown
                : chosen.status === "RECENT_VALID"
                  ? t.cvciMap.recent
                  : chosen.status}
            </span>
          )}
          {!displayed.has(chosen.id) && (
            <span role="status">{t.cvciMap.nativeOnly}</span>
          )}
          {chosen.eventTime && (
            <time dateTime={chosen.eventTime}>
              {new Intl.DateTimeFormat(locale, {
                timeZone: "Asia/Shanghai",
                dateStyle: "medium",
                timeStyle: "medium",
                hourCycle: "h23",
              }).format(new Date(chosen.eventTime))}{" "}
              (UTC+08:00)
            </time>
          )}
        </div>
      )}
      {layers.unavailable > 0 && (
        <p role="status">{t.cvciMap.omitted(layers.unavailable)}</p>
      )}
      {!options.length && !layers.unavailable && (
        <p role="status">{t.cvciMap.answerUnavailable}</p>
      )}
      {failed && (
        <Button variant="outline" size="sm" onClick={() => setFailed(false)}>
          {t.cvciMap.retry}
        </Button>
      )}
    </div>
  );
}

type Result = AnswerMapData | CvciMapRequestError["kind"];
function AnswerMapContent({
  threadId,
  mapId,
}: {
  threadId: string;
  mapId: string;
}) {
  const { t } = useI18n();
  const [result, setResult] = useState<Result | null>(null);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const request = new AbortController();
    void fetchAnswerMap(threadId, mapId, request.signal)
      .then((d) => {
        if (!request.signal.aborted) setResult(d);
      })
      .catch((error: unknown) => {
        if (!request.signal.aborted)
          setResult(
            error instanceof CvciMapRequestError ? error.kind : "retry",
          );
      });
    return () => request.abort();
  }, [threadId, mapId, attempt]);
  if (result && typeof result === "object")
    return <AnswerMapView data={result} />;
  const labels = t.cvciMap;
  return (
    <div role="status">
      {result === null
        ? labels.answerLoading
        : result === "denied"
          ? labels.answerDenied
          : result === "changed"
            ? labels.answerChanged
            : labels.answerUnavailable}
      {(result === "retry" || result === "unavailable") && (
        <Button
          size="sm"
          variant="outline"
          onClick={() => {
            setResult(null);
            setAttempt((a) => a + 1);
          }}
        >
          {labels.retry}
        </Button>
      )}
    </div>
  );
}

export function AnswerMapCard({
  threadId,
  mapId,
}: {
  threadId: string;
  mapId: string;
}) {
  const { t } = useI18n();
  const card = useRef<HTMLElement>(null);
  const visible = useRenderActivity(card, false, false);
  return (
    <section
      ref={card}
      className="text-muted-foreground bg-card grid w-full gap-2 rounded-xl border p-3 text-sm sm:p-4"
      aria-label={t.cvciMap.answerTitle}
    >
      <h3 className="text-foreground font-medium">{t.cvciMap.answerTitle}</h3>
      {visible ? (
        <AnswerMapContent
          key={`${threadId}:${mapId}`}
          threadId={threadId}
          mapId={mapId}
        />
      ) : (
        <p role="status">{t.cvciMap.answerLoading}</p>
      )}
    </section>
  );
}
