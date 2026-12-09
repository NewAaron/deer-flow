"use client";

import { useEffect, useMemo, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import {
  fenceColor,
  mapLayerOrder,
  mapLayers,
  mountAnswerMap,
  routeColor,
  type AnswerMapHandle,
  type MapSelection,
} from "@/core/cvci-map/answer-map";
import {
  CvciMapRequestError,
  fetchAnswerMap,
  type AnswerMapData,
  type MapLayerKind,
} from "@/core/cvci-map/api";
import { trajectoryColor } from "@/core/cvci-map/trajectory-map";
import { useRenderActivity } from "@/core/dom/render-activity";
import { useI18n } from "@/core/i18n/hooks";

const swatches = {
  trajectory: {
    className: "w-6 border-t-2 border-solid",
    style: { borderColor: trajectoryColor },
  },
  route: {
    className: "w-6 border-t-2 border-dashed",
    style: { borderColor: routeColor },
  },
  fence: {
    className: "h-3 w-4 rounded-sm border bg-emerald-500/20",
    style: { borderColor: fenceColor },
  },
  point: { className: "h-2 w-2 rounded-full bg-blue-600" },
} as const;

function AnswerMapView({
  data,
  config,
}: {
  data: AnswerMapData;
  config: NonNullable<AnswerMapData["config"]>;
}) {
  const { t, locale } = useI18n();
  const labels = t.cvciMap;
  const { start, end } = labels;
  const [phase, setPhase] = useState<"loading" | "ready" | "failed">("loading");
  const [attempt, setAttempt] = useState(0);
  const [selected, setSelected] = useState<MapSelection | null>(null);
  const [hidden, setHidden] = useState(() => new Set<MapLayerKind>());
  const hiddenLayers = useRef(hidden);
  const container = useRef<HTMLDivElement>(null);
  const handle = useRef<AnswerMapHandle>(null);
  const layers = useMemo(() => mapLayers(data, config), [data, config]);
  const hasLayers =
    layers.features.length > 0 || layers.trajectories.length > 0;
  const availableLayers = new Set<MapLayerKind>(
    layers.features.map((feature) => feature.kind),
  );
  if (layers.trajectories.length) availableLayers.add("trajectory");
  const featureOptions = layers.features.filter(
    (feature) => !hidden.has(feature.kind),
  );
  const selectedFeature =
    selected?.kind === "feature"
      ? data.features.find((feature) => feature.id === selected.id)
      : undefined;
  const selectedTrack =
    selected?.kind === "trajectory"
      ? layers.trajectories.find((track) => track.id === selected.id)
      : undefined;
  const selectedIndex = selected?.kind === "trajectory" ? selected.index : null;
  const observation =
    selectedIndex === null
      ? undefined
      : selectedTrack?.view.points[selectedIndex];

  useEffect(() => {
    if (!container.current || !hasLayers) return;
    const request = new AbortController();
    void mountAnswerMap(
      container.current,
      config,
      layers,
      { start, end },
      setSelected,
      request.signal,
    )
      .then((map) => {
        if (request.signal.aborted) {
          map.destroy();
          return;
        }
        for (const layer of hiddenLayers.current)
          map.setLayerVisible(layer, false);
        handle.current = map;
        setPhase("ready");
      })
      .catch(() => {
        if (!request.signal.aborted) setPhase("failed");
      });
    return () => {
      request.abort();
      handle.current?.destroy();
      handle.current = null;
    };
  }, [attempt, config, end, hasLayers, layers, start]);

  const dates = useMemo(
    () =>
      new Intl.DateTimeFormat(locale, {
        timeZone: "Asia/Shanghai",
        dateStyle: "medium",
        timeStyle: "medium",
        hourCycle: "h23",
      }),
    [locale],
  );
  const number = new Intl.NumberFormat(locale);

  function toggleLayer(kind: MapLayerKind) {
    const show = hidden.has(kind);
    const next = new Set(hidden);
    if (show) next.delete(kind);
    else next.add(kind);
    hiddenLayers.current = next;
    setHidden(next);
    handle.current?.setLayerVisible(kind, show);
    if (!show && selected) {
      const selectedKind =
        selected.kind === "trajectory"
          ? "trajectory"
          : layers.features.find((feature) => feature.id === selected.id)?.kind;
      if (selectedKind === kind) setSelected(null);
    }
  }

  return (
    <div className="grid gap-2">
      {hasLayers && (
        <div className="bg-muted relative isolate overflow-hidden rounded-md border">
          <div
            ref={container}
            role="region"
            aria-label={labels.answerTitle}
            className="h-64 w-full sm:h-80"
          />
          {phase !== "ready" && (
            <div className="bg-muted/95 absolute inset-0 z-10 grid content-center justify-items-center gap-2 px-4 text-center">
              <p role="status">
                {phase === "loading" ? labels.answerLoading : labels.amapFailed}
              </p>
              {phase === "failed" && (
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => {
                    setPhase("loading");
                    setAttempt((value) => value + 1);
                  }}
                >
                  {labels.retry}
                </Button>
              )}
            </div>
          )}
        </div>
      )}
      {phase === "ready" && (
        <>
          <div
            className="flex flex-wrap gap-2"
            role="group"
            aria-label={labels.layers}
          >
            {mapLayerOrder
              .filter((kind) => availableLayers.has(kind))
              .map((kind) => (
                <Button
                  key={kind}
                  size="sm"
                  variant="outline"
                  aria-pressed={!hidden.has(kind)}
                  className="aria-pressed:bg-accent"
                  onClick={() => toggleLayer(kind)}
                >
                  <span aria-hidden="true" {...swatches[kind]} />
                  {labels.layerNames[kind]}
                </Button>
              ))}
          </div>
          {!hidden.has("trajectory") &&
            layers.trajectories.map(({ id, label, data: track, view }) => (
              <div key={id} className="grid gap-1">
                <div className="flex flex-wrap items-center gap-2">
                  <strong className="text-foreground">
                    {label || track.plateNumber}
                  </strong>
                  <span>
                    {labels.counts(
                      number.format(view.points.length),
                      number.format(track.validPointCount),
                      number.format(track.rawPointCount),
                      number.format(track.segmentCount),
                    )}
                  </span>
                  {id !== selectedTrack?.id && (
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() =>
                        setSelected({ kind: "trajectory", id, index: 0 })
                      }
                    >
                      {labels.select}
                    </Button>
                  )}
                </div>
                {(track.pointsTruncated ||
                  view.points.length < track.validPointCount) && (
                  <p>{labels.filtered}</p>
                )}
              </div>
            ))}
          {featureOptions.length > 0 && (
            <div className="flex flex-wrap items-center gap-2 tabular-nums">
              <select
                className="text-foreground bg-background max-w-full rounded border p-1"
                aria-label={labels.selectFeature}
                value={selectedFeature?.id ?? ""}
                onChange={(event) => {
                  const id = event.target.value;
                  setSelected(id ? { kind: "feature", id } : null);
                }}
              >
                <option value="">{labels.selectFeature}</option>
                {featureOptions.map((feature) => (
                  <option key={feature.id} value={feature.id}>
                    {feature.label}
                  </option>
                ))}
              </select>
              {selectedFeature?.geometry.type === "Point" && (
                <span>
                  {selectedFeature.geometry.coordinates
                    .map((value) => value.toFixed(6))
                    .join(", ")}{" "}
                  ({selectedFeature.coordinateSystem})
                </span>
              )}
              {selectedFeature?.status && (
                <span>
                  {selectedFeature.status === "LAST_KNOWN"
                    ? labels.lastKnown
                    : selectedFeature.status === "RECENT_VALID"
                      ? labels.recent
                      : selectedFeature.status}
                </span>
              )}
              {selectedFeature?.eventTime && (
                <time dateTime={selectedFeature.eventTime}>
                  {dates.format(new Date(selectedFeature.eventTime))}{" "}
                  (UTC+08:00)
                </time>
              )}
            </div>
          )}
          {selectedTrack && selectedIndex !== null && observation && (
            <div
              className="flex flex-wrap items-center gap-2 tabular-nums"
              aria-live="polite"
            >
              <Button
                size="sm"
                variant="outline"
                disabled={selectedIndex === 0}
                onClick={() =>
                  setSelected({
                    kind: "trajectory",
                    id: selectedTrack.id,
                    index: selectedIndex - 1,
                  })
                }
              >
                {labels.previous}
              </Button>
              <Button
                size="sm"
                variant="outline"
                disabled={
                  selectedIndex + 1 === selectedTrack.view.points.length
                }
                onClick={() =>
                  setSelected({
                    kind: "trajectory",
                    id: selectedTrack.id,
                    index: selectedIndex + 1,
                  })
                }
              >
                {labels.next}
              </Button>
              <time dateTime={observation.eventTime}>
                {dates.format(new Date(observation.eventTime))} (UTC+08:00)
              </time>
              <span>
                {labels.coordinates} {observation.longitude.toFixed(6)},{" "}
                {observation.latitude.toFixed(6)}
              </span>
              {observation.speedKmh !== null && (
                <span>
                  {labels.speed} {number.format(observation.speedKmh)} km/h
                </span>
              )}
            </div>
          )}
        </>
      )}
      {layers.unavailable > 0 && (
        <p role="status">{labels.omitted(layers.unavailable)}</p>
      )}
      {!hasLayers && layers.unavailable === 0 && (
        <p role="status">{labels.answerUnavailable}</p>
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
  const labels = t.cvciMap;
  const [result, setResult] = useState<Result | null>(null);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const request = new AbortController();
    void fetchAnswerMap(threadId, mapId, request.signal)
      .then((data) => {
        if (!request.signal.aborted) setResult(data);
      })
      .catch((error: unknown) => {
        if (!request.signal.aborted)
          setResult(
            error instanceof CvciMapRequestError ? error.kind : "retry",
          );
      });
    return () => request.abort();
  }, [threadId, mapId, attempt]);

  if (result && typeof result === "object" && result.config) {
    return <AnswerMapView data={result} config={result.config} />;
  }
  const missingConfig = result !== null && typeof result === "object";
  const message =
    result === null
      ? labels.answerLoading
      : result === "denied"
        ? labels.answerDenied
        : result === "changed"
          ? labels.answerChanged
          : missingConfig
            ? labels.amapUnavailable
            : labels.answerUnavailable;
  return (
    <div className="flex items-center gap-3">
      <p role="status">{message}</p>
      {(missingConfig || result === "retry" || result === "unavailable") && (
        <Button
          size="sm"
          variant="outline"
          onClick={() => {
            setResult(null);
            setAttempt((value) => value + 1);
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
