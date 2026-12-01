import { throwGatewayApiError } from "@/core/api/errors";
import { fetch as fetchWithAuth } from "@/core/api/fetcher";

import type { CvciPassageImageSlot } from "./tool-result";

const maxImageBytes = 5 * 1024 * 1024;

type Preview = { blob: Blob } | { url: string };

export async function fetchCvciPassageImage(
  threadId: string,
  cardId: string,
  slot: CvciPassageImageSlot,
  signal: AbortSignal,
): Promise<Preview> {
  const path = `/api/threads/${encodeURIComponent(threadId)}/passage-images/${encodeURIComponent(cardId)}/${slot.imageType}`;
  const response = await fetchWithAuth(path, {
    cache: "no-store",
    redirect: "error",
    signal,
  });
  if (!response.ok) {
    return throwGatewayApiError(response, "Unable to load the passage image");
  }
  const mediaType = response.headers
    .get("content-type")
    ?.split(";", 1)[0]
    ?.trim();
  if (slot.storageType === "LINK") {
    if (mediaType !== "application/json")
      throw new Error("Unexpected response");
    const link = (await response.json()) as {
      storageType?: unknown;
      url?: unknown;
    };
    if (
      link.storageType !== "LINK" ||
      typeof link.url !== "string" ||
      link.url.length > 4096
    ) {
      throw new Error("Invalid media link");
    }
    const url = new URL(link.url);
    if (
      !["http:", "https:"].includes(url.protocol) ||
      !url.hostname ||
      url.username ||
      url.password
    ) {
      throw new Error("Invalid media link");
    }
    return { url: url.href };
  }
  if (mediaType !== "image/jpeg" && mediaType !== "image/png") {
    throw new Error("Unexpected passage image media type");
  }
  const blob = await response.blob();
  if (blob.size === 0 || blob.size > maxImageBytes) {
    throw new Error("Unexpected passage image size");
  }
  return { blob };
}
