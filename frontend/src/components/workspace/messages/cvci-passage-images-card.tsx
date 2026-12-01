"use client";

import { CameraIcon, Maximize2Icon } from "lucide-react";
import { useEffect, useId, useState } from "react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { GatewayApiError, UnauthorizedError } from "@/core/api/errors";
import { fetchCvciPassageImage } from "@/core/cvci-passage-images/api";
import {
  type CvciPassageImages,
  type CvciPassageImageSlot,
  passageImageTypes,
  type PassageImageType,
} from "@/core/cvci-passage-images/tool-result";
import { useI18n } from "@/core/i18n/hooks";

type Failure = "denied" | "missing" | "session" | "failed" | "linkFailed";
type Preview =
  | { status: "idle" }
  | { status: "loading" }
  | { status: "ready"; src: string }
  | { status: "error"; reason: Failure };

function failureReason(error: unknown, linked: boolean): Failure {
  if (
    error instanceof UnauthorizedError ||
    (error instanceof GatewayApiError &&
      error.code === "cvci_passage_image_session_unavailable")
  ) {
    return "session";
  }
  if (error instanceof GatewayApiError) {
    if (error.status === 403) return "denied";
    if (error.status === 404 || error.status === 409) return "missing";
  }
  return linked ? "linkFailed" : "failed";
}

function PassagePhoto({
  threadId,
  cardId,
  slot,
}: {
  threadId: string;
  cardId: string;
  slot: CvciPassageImageSlot;
}) {
  const { t } = useI18n();
  const labels = t.cvciPassageImages;
  const { imageType, storageType } = slot;
  const linked = storageType === "LINK";
  const [attempt, setAttempt] = useState(linked ? 0 : 1);
  const [preview, setPreview] = useState<Preview>({
    status: linked ? "idle" : "loading",
  });

  useEffect(() => {
    if (!attempt) return;
    const controller = new AbortController();
    let objectUrl: string | undefined;
    void fetchCvciPassageImage(
      threadId,
      cardId,
      { imageType, storageType },
      controller.signal,
    )
      .then((result) => {
        if (controller.signal.aborted) return;
        if ("blob" in result) {
          objectUrl = URL.createObjectURL(result.blob);
          setPreview({ status: "ready", src: objectUrl });
        } else {
          setPreview({ status: "ready", src: result.url });
        }
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) {
          setPreview({ status: "error", reason: failureReason(error, linked) });
        }
      });
    return () => {
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [attempt, cardId, imageType, linked, storageType, threadId]);

  function load() {
    setPreview({ status: "loading" });
    setAttempt((count) => count + 1);
  }

  function failedToDisplay() {
    setPreview({ status: "error", reason: linked ? "linkFailed" : "failed" });
  }

  if (preview.status === "idle") {
    return (
      <Button type="button" size="sm" variant="outline" onClick={load}>
        {labels.loadLink}
      </Button>
    );
  }
  if (preview.status === "loading") {
    return <p role="status">{labels.loading}</p>;
  }
  if (preview.status === "error") {
    return (
      <div className="space-y-2">
        <p role="status">{labels[preview.reason]}</p>
        {(preview.reason === "failed" || preview.reason === "linkFailed") && (
          <Button type="button" size="sm" variant="outline" onClick={load}>
            {labels.retry}
          </Button>
        )}
      </div>
    );
  }

  const label = labels[imageType];
  return (
    <Dialog>
      <div className="bg-muted/50 flex min-w-0 justify-center rounded-md">
        <img
          alt={label}
          src={preview.src}
          referrerPolicy="no-referrer"
          onError={failedToDisplay}
          className="max-h-72 max-w-full object-contain"
        />
      </div>
      <DialogTrigger asChild>
        <Button type="button" size="sm" variant="outline">
          <Maximize2Icon aria-hidden="true" />
          {labels.enlarge}
        </Button>
      </DialogTrigger>
      <DialogContent
        className="w-[calc(100%-2rem)] sm:max-w-5xl"
        aria-describedby={undefined}
      >
        <DialogTitle>{label}</DialogTitle>
        <img
          alt={label}
          src={preview.src}
          referrerPolicy="no-referrer"
          onError={failedToDisplay}
          className="mx-auto max-h-[75dvh] max-w-full object-contain"
        />
      </DialogContent>
    </Dialog>
  );
}

export function CvciPassageImagesCard({
  threadId,
  passage,
  waitForResult = false,
}: {
  threadId: string;
  passage: CvciPassageImages;
  waitForResult?: boolean;
}) {
  const { locale, t } = useI18n();
  const labels = t.cvciPassageImages;
  const titleId = useId();
  const [selected, setSelected] = useState<PassageImageType>("OVERVIEW");
  const slot = passage.images.find((item) => item.imageType === selected);
  const capturedAt = new Intl.DateTimeFormat(locale, {
    dateStyle: "medium",
    timeStyle: "medium",
    timeZone: "Asia/Shanghai",
  }).format(new Date(passage.occurredAt));

  return (
    <section
      aria-labelledby={titleId}
      className="bg-card grid w-full min-w-0 gap-3 rounded-xl border p-3 text-sm sm:p-4"
    >
      <div className="flex min-w-0 items-start gap-3">
        <div className="bg-muted text-muted-foreground grid size-9 shrink-0 place-items-center rounded-md">
          <CameraIcon aria-hidden="true" className="size-4" />
        </div>
        <div className="min-w-0 space-y-0.5">
          <h3 id={titleId} className="font-medium">
            {labels.title}
          </h3>
          <p className="text-muted-foreground [overflow-wrap:anywhere]">
            {passage.checkpointName && <>{passage.checkpointName} · </>}
            <time dateTime={passage.occurredAt}>{capturedAt}</time> (
            {labels.timezone})
          </p>
        </div>
      </div>
      <div
        className="flex flex-wrap gap-2"
        role="group"
        aria-label={labels.types}
      >
        {passageImageTypes.map((type) => (
          <Button
            key={type}
            type="button"
            size="sm"
            variant={selected === type ? "secondary" : "outline"}
            aria-pressed={selected === type}
            onClick={() => setSelected(type)}
          >
            {labels[type]}
          </Button>
        ))}
      </div>
      <div className="text-muted-foreground space-y-2">
        {waitForResult ? (
          <p role="status">{labels.preparing}</p>
        ) : slot ? (
          <PassagePhoto
            key={selected}
            threadId={threadId}
            cardId={passage.cardId}
            slot={slot}
          />
        ) : (
          <p role="status">{labels.missing}</p>
        )}
      </div>
    </section>
  );
}
