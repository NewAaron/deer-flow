"use client";

import { DownloadIcon, EyeIcon, FileTextIcon, XIcon } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { GatewayApiError, UnauthorizedError } from "@/core/api/errors";
import { fetchCvciPermitOriginal } from "@/core/cvci-permit-original/api";
import type { CvciPermitOriginal } from "@/core/cvci-permit-original/tool-result";
import { useI18n } from "@/core/i18n/hooks";
import { formatUploadSize } from "@/core/uploads/file-validation";

type Action = "preview" | "download";
type UnavailableReason = "changed" | "denied" | "unavailable" | "session";

function unavailableReason(error: unknown): UnavailableReason | null {
  if (error instanceof UnauthorizedError) return "session";
  if (!(error instanceof GatewayApiError)) return null;
  if (error.code === "cvci_permit_original_session_unavailable")
    return "session";
  if (error.status === 401 || error.status === 403) return "denied";
  if (error.status === 404) return "unavailable";
  if (error.status === 409) return "changed";
  return null;
}

function downloadOriginal(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  try {
    link.href = url;
    link.download = filename;
    document.body.append(link);
    link.click();
  } finally {
    link.remove();
    URL.revokeObjectURL(url);
  }
}

export function CvciPermitOriginalCard({
  threadId,
  original,
  waitForResult = false,
}: {
  threadId: string;
  original: CvciPermitOriginal;
  waitForResult?: boolean;
}) {
  const { t } = useI18n();
  const labels = t.cvciPermitOriginal;
  const title =
    original.permitKind === "TRANSPORT" ? labels.transport : labels.disposal;
  const titleId = useId();
  const previewId = useId();
  const request = useRef<AbortController | null>(null);
  const preview = useRef<string | null>(null);
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [pending, setPending] = useState<Action | null>(null);
  const [unavailable, setUnavailable] = useState<UnavailableReason | null>(
    null,
  );
  const [failure, setFailure] = useState<Action | null>(null);

  useEffect(() => {
    return () => {
      request.current?.abort();
      if (preview.current) URL.revokeObjectURL(preview.current);
    };
  }, []);

  function hidePreview() {
    if (!preview.current) return;
    URL.revokeObjectURL(preview.current);
    preview.current = null;
    setPreviewUrl(null);
  }

  async function readOriginal(action: Action) {
    if (request.current || waitForResult || unavailable) return;
    const controller = new AbortController();
    request.current = controller;
    setPending(action);
    setFailure(null);
    try {
      const blob = await fetchCvciPermitOriginal(
        threadId,
        original,
        action === "download",
        controller.signal,
      );
      if (controller.signal.aborted) return;
      if (action === "download") {
        downloadOriginal(blob, original.filename);
      } else {
        preview.current = URL.createObjectURL(blob);
        setPreviewUrl(preview.current);
      }
    } catch (error) {
      if (controller.signal.aborted) return;
      const reason = unavailableReason(error);
      if (reason) {
        hidePreview();
        setUnavailable(reason);
      } else {
        setFailure(action);
      }
    } finally {
      request.current = null;
      if (!controller.signal.aborted) setPending(null);
    }
  }

  const disabled = waitForResult || pending !== null || unavailable !== null;
  const error = unavailable
    ? labels[unavailable]
    : failure === "preview"
      ? labels.previewFailed
      : failure === "download"
        ? labels.downloadFailed
        : null;
  const loading =
    pending === "preview"
      ? labels.previewing
      : pending === "download"
        ? labels.downloading
        : waitForResult
          ? labels.preparing
          : null;

  return (
    <section
      aria-labelledby={titleId}
      className="bg-card grid w-full min-w-0 gap-3 rounded-xl border p-3 text-sm sm:p-4"
    >
      <div className="flex min-w-0 items-start gap-3">
        <div className="bg-muted text-muted-foreground grid size-9 shrink-0 place-items-center rounded-md">
          <FileTextIcon aria-hidden="true" className="size-4" />
        </div>
        <div className="min-w-0 space-y-0.5">
          <h3 id={titleId} className="text-foreground font-medium">
            {title}
          </h3>
          <p className="text-muted-foreground [overflow-wrap:anywhere]">
            {original.permitCode && <>{original.permitCode} · </>}
            {original.filename} · {formatUploadSize(original.sizeBytes)}
          </p>
        </div>
      </div>
      <div className="flex flex-wrap gap-2">
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={disabled}
          aria-expanded={previewUrl !== null}
          aria-controls={previewUrl ? previewId : undefined}
          onClick={() => {
            if (previewUrl) hidePreview();
            else void readOriginal("preview");
          }}
        >
          {previewUrl ? (
            <XIcon aria-hidden="true" />
          ) : (
            <EyeIcon aria-hidden="true" />
          )}
          {previewUrl ? labels.closePreview : labels.preview}
        </Button>
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={disabled}
          onClick={() => void readOriginal("download")}
        >
          <DownloadIcon aria-hidden="true" />
          {labels.download}
        </Button>
      </div>
      {loading && (
        <p role="status" className="text-muted-foreground">
          {loading}
        </p>
      )}
      {error && (
        <p role="status" className="text-muted-foreground">
          {error}
        </p>
      )}
      {previewUrl && (
        <div
          id={previewId}
          className="bg-muted/40 min-w-0 overflow-hidden rounded-lg border"
        >
          {original.mediaType === "application/pdf" ? (
            // Chrome's native PDF viewer requires a frame without sandbox.
            // The Blob is only created after a successful PDF-typed response.
            <iframe
              className="block h-[clamp(18rem,65dvh,44rem)] w-full border-0"
              src={previewUrl}
              title={original.filename}
            />
          ) : (
            <img
              className="mx-auto block max-h-[70dvh] max-w-full object-contain"
              src={previewUrl}
              alt={original.filename}
              onError={() => {
                hidePreview();
                setFailure("preview");
              }}
            />
          )}
        </div>
      )}
    </section>
  );
}
