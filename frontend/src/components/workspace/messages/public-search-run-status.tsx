import { useQuery } from "@tanstack/react-query";

import { useI18n } from "@/core/i18n/hooks";
import {
  latestPublicSearchStatus,
  publicSearchStatusQuery,
  type PublicSearchStatus,
} from "@/core/threads/public-search";

export function PublicSearchHistoryWarmup({
  threadId,
  runId,
}: {
  threadId: string;
  runId: string;
}) {
  useQuery(publicSearchStatusQuery(threadId, runId));
  return null;
}

export function PublicSearchRunStatus({
  threadId,
  runId,
  live,
  active,
}: {
  threadId: string;
  runId: string;
  live?: PublicSearchStatus;
  active: boolean;
}) {
  const { t } = useI18n();
  const history = useQuery(publicSearchStatusQuery(threadId, runId));
  const status = latestPublicSearchStatus(history.data, live);
  if (!status && (active || history.isPending)) return null;

  const label = status
    ? status.reason
      ? t.publicSearch.reasons[status.reason]
      : t.publicSearch.phases[status.phase]
    : history.isError
      ? t.publicSearch.unavailable
      : t.publicSearch.unrecorded;
  const provider =
    status?.provider && t.publicSearch.providers[status.provider];
  const counts = status
    ? t.publicSearch.counts(
        status.query_count,
        status.attempt_count,
        status.retry_count,
        status.result_count,
      )
    : null;
  const permission =
    status?.requested && status.phase !== "authorized"
      ? status.authorized
        ? t.publicSearch.authorized
        : t.publicSearch.requested
      : null;
  return (
    <div
      className="text-muted-foreground mt-2 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs"
      data-testid="public-search-status"
      data-run-id={runId}
      role={active ? "status" : undefined}
    >
      <span>{t.publicSearch.label}</span>
      {permission && <span>{permission}</span>}
      <span>{label}</span>
      {provider && <span>{provider}</span>}
      {counts && <span>{counts}</span>}
      {status?.image_status && status.image_status !== "not_requested" && (
        <span>
          {t.publicSearch.imageStatus[status.image_status](
            status.image_count ?? 0,
          )}
        </span>
      )}
    </div>
  );
}
