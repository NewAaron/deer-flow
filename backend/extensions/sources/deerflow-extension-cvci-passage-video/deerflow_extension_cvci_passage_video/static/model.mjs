const UUID =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
const ISO =
  /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})$/;
const ID = /^[1-9]\d{0,18}$/;

function object(value) {
  return !!value && typeof value === "object" && !Array.isArray(value);
}
function fields(value, keys) {
  return object(value) && Object.keys(value).every((key) => keys.includes(key));
}
function text(value, limit) {
  return value === null || (typeof value === "string" && value.length <= limit);
}
function integer(value, min, max = Number.MAX_SAFE_INTEGER) {
  return Number.isSafeInteger(value) && value >= min && value <= max;
}
export function instant(value) {
  if (typeof value !== "string" || !ISO.test(value))
    throw new Error("Invalid time");
  const time = Date.parse(value);
  if (!Number.isFinite(time)) throw new Error("Invalid time");
  return time;
}

/** Metadata has no URL/token field and never coerces precision-sensitive IDs. */
export function parsePayload(value) {
  if (
    !fields(value, [
      "kind",
      "items",
      "total",
      "pageNo",
      "pageSize",
      "hasMore",
      "from",
      "until",
    ]) ||
    !["list", "video"].includes(value.kind) ||
    !Array.isArray(value.items) ||
    value.items.length > 100 ||
    !integer(value.total, 0) ||
    !integer(value.pageNo, 1) ||
    !integer(value.pageSize, 1, 100) ||
    value.items.length > value.pageSize ||
    value.total < value.items.length ||
    typeof value.hasMore !== "boolean" ||
    (value.kind === "video" && value.items.length !== 1) ||
    instant(value.from) > instant(value.until)
  )
    throw new Error("Invalid passage card");
  const ids = new Set();
  for (const item of value.items) {
    if (
      !fields(item, [
        "cardId",
        "passageId",
        "occurredAt",
        "plate",
        "sourcePlaceName",
      ]) ||
      typeof item.cardId !== "string" ||
      !UUID.test(item.cardId) ||
      ids.has(item.cardId) ||
      typeof item.passageId !== "string" ||
      !ID.test(item.passageId) ||
      BigInt(item.passageId) > 9223372036854775807n ||
      !text(item.plate, 80) ||
      !text(item.sourcePlaceName, 500)
    )
      throw new Error("Invalid passage item");
    instant(item.occurredAt);
    ids.add(item.cardId);
  }
  return value;
}

/** ICC signed HLS URLs are memory-only; never accept inline credentials or mixed content. */
export function playbackURL(value, pageProtocol) {
  if (typeof value !== "string" || value.length > 8192)
    throw new Error("Invalid playback URL");
  const url = new URL(value);
  if (
    !["http:", "https:"].includes(url.protocol) ||
    url.username ||
    url.password ||
    url.hash ||
    (pageProtocol === "https:" && url.protocol !== "https:") ||
    !url.pathname.endsWith(".m3u8") ||
    [...url.searchParams.keys()].some((key) => key !== "token") ||
    url.searchParams.getAll("token").length > 1 ||
    (url.searchParams.has("token") && !url.searchParams.get("token"))
  )
    throw new Error("Unsafe playback URL");
  return url.href;
}

/** All server dates must carry an explicit offset. Local times are not guessed. */
export function parseSession(value, passageId, pageProtocol) {
  if (
    !object(value) ||
    value.passageId !== passageId ||
    !Array.isArray(value.segments) ||
    value.segments.length > 120 ||
    !Array.isArray(value.missingRanges) ||
    value.missingRanges.length > 121
  )
    throw new Error("Invalid video session");
  const start = instant(value.startTime);
  const end = instant(value.endTime);
  const capture = instant(value.captureTime);
  if (
    start >= end ||
    end - start > 40000 ||
    capture < start ||
    capture > end ||
    instant(value.expiresAt) <= Date.now()
  )
    throw new Error("Invalid video window");
  let previousEnd = start;
  const segments = value.segments.map((segment) => {
    if (!object(segment)) throw new Error("Invalid segment");
    const from = instant(segment.startTime);
    const until = instant(segment.endTime);
    if (
      from < previousEnd ||
      until <= from ||
      until > end ||
      !Number.isFinite(segment.durationSeconds) ||
      segment.durationSeconds <= 0 ||
      Math.abs(segment.durationSeconds * 1000 - (until - from)) > 1000
    )
      throw new Error("Invalid segment range");
    previousEnd = until;
    return {
      ...segment,
      playbackUrl: playbackURL(segment.playbackUrl, pageProtocol),
    };
  });
  const missingRanges = value.missingRanges.map((range) => {
    if (
      !object(range) ||
      instant(range.startTime) < start ||
      instant(range.endTime) > end ||
      instant(range.endTime) <= instant(range.startTime)
    )
      throw new Error("Invalid missing range");
    return { startTime: range.startTime, endTime: range.endTime };
  });
  return { ...value, segments, missingRanges };
}
