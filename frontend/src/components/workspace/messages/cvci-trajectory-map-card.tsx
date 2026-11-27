"use client";

import { useEffect, useMemo, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import {
  CvciMapRequestError,
  fetchCvciMap,
  type CvciMapData,
} from "@/core/cvci-map/api";
import {
  mountTrajectoryMap,
  prepareTrajectoryView,
  type TrajectoryMapHandle,
} from "@/core/cvci-map/trajectory-map";
import { useRenderActivity } from "@/core/dom/render-activity";
import { useI18n } from "@/core/i18n/hooks";

type MapCardProps = { threadId: string; mapId: string };
type LoadResult =
  | { kind: "loaded"; data: CvciMapData }
  | { kind: CvciMapRequestError["kind"] };

function TrajectoryCardContent({ threadId, mapId }: MapCardProps) {
  const { t } = useI18n();
  const labels = t.cvciMap;
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<LoadResult | null>(null);

  useEffect(() => {
    const request = new AbortController();
    void fetchCvciMap(threadId, mapId, request.signal)
      .then((data) => {
        if (!request.signal.aborted) setResult({ kind: "loaded", data });
      })
      .catch((error: unknown) => {
        if (!request.signal.aborted) {
          setResult({
            kind: error instanceof CvciMapRequestError ? error.kind : "retry",
          });
        }
      });
    return () => request.abort();
  }, [attempt, mapId, threadId]);

  if (!result) return <p role="status">{labels.loading}</p>;
  if (result.kind === "loaded") {
    return <TrajectoryMapView data={result.data} />;
  }

  const message = result.kind === "retry" ? labels.failed : labels[result.kind];
  return (
    <div className="flex items-center gap-3">
      <p role="status">{message}</p>
      {(result.kind === "retry" || result.kind === "unavailable") && (
        <Button
          variant="outline"
          size="sm"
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

function TrajectoryMapView({ data }: { data: CvciMapData }) {
  const { t, locale } = useI18n();
  const labels = t.cvciMap;
  const view = useMemo(() => prepareTrajectoryView(data), [data]);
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
  const container = useRef<HTMLDivElement>(null);
  const handle = useRef<TrajectoryMapHandle>(null);
  const [phase, setPhase] = useState<"loading" | "ready" | "failed">("loading");
  const [attempt, setAttempt] = useState(0);
  const [selectedIndex, setSelectedIndex] = useState<number | null>(null);
  const selected = selectedIndex === null ? null : view.points[selectedIndex];
  const number = new Intl.NumberFormat(locale);
  const { start, end } = labels;

  useEffect(() => {
    if (!container.current || view.points.length === 0) return;
    const request = new AbortController();
    void mountTrajectoryMap(
      container.current,
      data.config,
      view,
      { start, end },
      setSelectedIndex,
      request.signal,
    )
      .then((map) => {
        if (request.signal.aborted) {
          map.destroy();
          return;
        }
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
  }, [attempt, data.config, end, start, view]);

  return (
    <>
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        {data.plateNumber && (
          <strong className="text-foreground">{data.plateNumber}</strong>
        )}
        <span>
          {dates.formatRange(new Date(data.from), new Date(data.until))}{" "}
          (UTC+08:00)
        </span>
      </div>
      <p>
        {labels.counts(
          number.format(view.points.length),
          number.format(data.validPointCount),
          number.format(data.rawPointCount),
          number.format(data.segmentCount),
        )}
      </p>
      {(data.pointsTruncated || view.points.length < data.validPointCount) && (
        <p>{labels.filtered}</p>
      )}
      {view.points.length === 0 ? (
        <p role="status">{labels.empty}</p>
      ) : (
        <>
          <div className="bg-muted relative isolate overflow-hidden rounded-md border">
            <div
              ref={container}
              aria-label={labels.title}
              className="h-64 w-full sm:h-80"
              role="region"
            />
            {phase !== "ready" && (
              <div className="bg-muted/95 absolute inset-0 z-10 grid content-center justify-items-center gap-2 px-4 text-center">
                <p role="status">
                  {phase === "loading" ? labels.loading : labels.failed}
                </p>
                {phase === "failed" && (
                  <Button
                    variant="outline"
                    size="sm"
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
          {phase === "ready" && (
            <div className="flex flex-wrap gap-2">
              <Button
                variant="outline"
                size="sm"
                onClick={() => handle.current?.fit()}
              >
                {labels.fit}
              </Button>
              {selectedIndex === null ? (
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => setSelectedIndex(0)}
                >
                  {labels.select}
                </Button>
              ) : (
                <>
                  <Button
                    variant="outline"
                    size="sm"
                    disabled={selectedIndex === 0}
                    onClick={() => setSelectedIndex(selectedIndex - 1)}
                  >
                    {labels.previous}
                  </Button>
                  <Button
                    variant="outline"
                    size="sm"
                    disabled={selectedIndex + 1 === view.points.length}
                    onClick={() => setSelectedIndex(selectedIndex + 1)}
                  >
                    {labels.next}
                  </Button>
                </>
              )}
            </div>
          )}
          {selected && (
            <div
              className="flex flex-wrap gap-x-3 gap-y-1 tabular-nums"
              aria-live="polite"
            >
              <time dateTime={selected.eventTime}>
                {dates.format(new Date(selected.eventTime))}
              </time>
              <span>
                {labels.coordinates} {selected.longitude.toFixed(6)},{" "}
                {selected.latitude.toFixed(6)}
              </span>
              {selected.speedKmh !== null && (
                <span>
                  {labels.speed} {number.format(selected.speedKmh)} km/h
                </span>
              )}
            </div>
          )}
        </>
      )}
    </>
  );
}

export function CvciTrajectoryMapCard({
  threadId,
  mapId,
  waitForResult = false,
}: MapCardProps & { waitForResult?: boolean }) {
  const { t } = useI18n();
  const card = useRef<HTMLElement>(null);
  const visible = useRenderActivity(card, false, false);

  return (
    <section
      ref={card}
      className="text-muted-foreground bg-card grid w-full gap-2 rounded-xl border p-3 text-sm sm:p-4"
      aria-label={t.cvciMap.title}
    >
      <h3 className="text-foreground font-medium">{t.cvciMap.title}</h3>
      {visible && !waitForResult ? (
        <TrajectoryCardContent
          key={`${threadId}:${mapId}`}
          threadId={threadId}
          mapId={mapId}
        />
      ) : (
        <p role="status">{t.cvciMap.loading}</p>
      )}
    </section>
  );
}
