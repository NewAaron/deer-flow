import { throwGatewayApiError } from "@/core/api/errors";
import { fetch as fetchWithAuth } from "@/core/api/fetcher";

import type { CvciPermitOriginal } from "./tool-result";

export async function fetchCvciPermitOriginal(
  threadId: string,
  original: CvciPermitOriginal,
  download: boolean,
  signal: AbortSignal,
): Promise<Blob> {
  const path = `/api/threads/${encodeURIComponent(threadId)}/permit-originals/${encodeURIComponent(original.documentId)}`;
  const response = await fetchWithAuth(
    download ? `${path}?download=true` : path,
    {
      cache: "no-store",
      redirect: "error",
      signal,
    },
  );
  if (!response.ok) {
    return throwGatewayApiError(response, "Unable to load the original permit");
  }
  const mediaType = response.headers
    .get("content-type")
    ?.split(";", 1)[0]
    ?.trim();
  if (mediaType !== original.mediaType) {
    throw new Error("Unexpected original permit media type");
  }
  const blob = await response.blob();
  if (blob.size !== original.sizeBytes) {
    throw new Error("Unexpected original permit file size");
  }
  return blob.slice(0, blob.size, mediaType);
}
