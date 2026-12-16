import type { Message } from "@langchain/langgraph-sdk";
import { useQuery } from "@tanstack/react-query";
import { createContext, useContext, useState, type ReactNode } from "react";

import {
  Dialog,
  DialogContent,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { resolveMessageImageURL } from "@/core/artifacts/utils";
import type {
  PublicSearchEvidence,
  PublicSearchImage,
} from "@/core/citations/public-search";
import { useI18n } from "@/core/i18n/hooks";
import {
  latestPublicSearchStatus,
  publicSearchStatusQuery,
  type PublicSearchStatus,
} from "@/core/threads/public-search";

import { MarkdownContent, type MarkdownContentProps } from "./markdown-content";
import { WebSourcesContext } from "./markdown-link";

const noSources = new Set<string>();
const AnswerMedia = createContext<ReactNode>(null);

/** Insert once at a paragraph boundary. Keep compound Markdown blocks intact. */
export function AnswerMarkdown(props: MarkdownContentProps) {
  const media = useContext(AnswerMedia);
  const { content } = props;
  const gap =
    media && !props.isLoading ? /\r?\n[ \t]*\r?\n/.exec(content) : null;
  if (gap) {
    const first = content.slice(0, gap.index);
    const rest = content.slice(gap.index + gap[0].length);
    if (
      rest.trim() &&
      /^(?:\*\*)?[\p{L}\p{N}]/u.test(first) &&
      !/^\d+[.)]\s|[\r\n|`]|\[\^|\]\[|\\\[|\$\$/.test(first) &&
      !/^\s*\[[^\]]+\]:/m.test(content)
    ) {
      return (
        <>
          <MarkdownContent {...props} content={first} />
          {media}
          <MarkdownContent {...props} content={rest} />
        </>
      );
    }
  }
  return (
    <>
      <MarkdownContent {...props} />
      {media}
    </>
  );
}

export interface SearchAnswers {
  threadId: string;
  evidence: ReadonlyMap<string | Message, PublicSearchEvidence>;
  live?: ReadonlyMap<string, PublicSearchStatus>;
}

function RelatedImage({
  image,
  threadId,
}: {
  image: PublicSearchImage;
  threadId: string;
}) {
  const { t } = useI18n();
  const [failed, setFailed] = useState(false);
  const src = resolveMessageImageURL(image.path, threadId, []);
  return (
    <figure className="my-2 max-w-sm space-y-1.5">
      {failed ? (
        <span className="text-muted-foreground text-sm">
          {t.publicSearch.imageFailed}
        </span>
      ) : (
        <Dialog>
          <DialogTrigger asChild>
            <button
              type="button"
              aria-label={t.publicSearch.enlargeImage + " " + image.title}
              className="bg-muted/40 flex w-full cursor-zoom-in justify-center overflow-hidden rounded-lg border"
            >
              <img
                src={src}
                alt={image.title}
                loading="lazy"
                decoding="async"
                className="max-h-72 max-w-full object-contain"
                onError={() => setFailed(true)}
              />
            </button>
          </DialogTrigger>
          <DialogContent
            className="w-[calc(100%-2rem)] sm:max-w-5xl"
            aria-describedby={undefined}
          >
            <DialogTitle>{image.title}</DialogTitle>
            <img
              src={src}
              alt={image.title}
              className="mx-auto max-h-[75dvh] max-w-full object-contain"
              onError={() => setFailed(true)}
            />
          </DialogContent>
        </Dialog>
      )}
      <figcaption className="text-muted-foreground flex flex-wrap gap-x-2 text-xs">
        <span>{t.publicSearch.relatedImage}</span>
        <a
          className="text-primary underline underline-offset-2"
          href={image.source}
          target="_blank"
          rel="noopener noreferrer"
        >
          {t.publicSearch.imageSource}
        </a>
      </figcaption>
    </figure>
  );
}

function EvidenceAnswer({
  search,
  evidence,
  showImages,
  children,
}: {
  search: SearchAnswers;
  evidence: PublicSearchEvidence;
  showImages: boolean;
  children: ReactNode;
}) {
  const { t } = useI18n();
  const { runId, urls, images, imageSources } = evidence;
  const history = useQuery(publicSearchStatusQuery(search.threadId, runId));
  const status = latestPublicSearchStatus(
    history.data,
    search.live?.get(runId),
  );
  const matched =
    (!status && !history.isPending) ||
    (status?.authorized &&
      status.reason === "matched" &&
      status.result_count > 0);
  const imagesMatched =
    (!status && !history.isPending) ||
    (status?.authorized &&
      status.image_status === "matched" &&
      (status.image_count ?? 0) > 0);
  const imagesUnavailable =
    (!status && !history.isPending) ||
    (status?.authorized && status.image_status === "unavailable");
  let media: ReactNode = null;
  if (showImages && imagesMatched && images.length) {
    media = images.map((image) => (
      <RelatedImage key={image.path} image={image} threadId={search.threadId} />
    ));
  } else if (showImages && imagesUnavailable && imageSources.length) {
    media = (
      <div className="my-3 space-y-1 text-sm">
        <p className="text-muted-foreground">
          {t.publicSearch.imageSourcePages}
        </p>
        {imageSources.map(({ source, title }) => (
          <a
            key={source}
            className="text-primary block w-fit break-words underline underline-offset-2"
            href={source}
            target="_blank"
            rel="noopener noreferrer"
          >
            {title}
          </a>
        ))}
      </div>
    );
  }
  return (
    <WebSourcesContext.Provider
      value={{ threadId: search.threadId, urls: matched ? urls : noSources }}
    >
      <AnswerMedia.Provider value={media}>{children}</AnswerMedia.Provider>
    </WebSourcesContext.Provider>
  );
}

/** Scope only assistant Markdown. User input, artifacts and knowledge citations retain their normal handlers. */
export function PublicSearchAnswer({
  search,
  message,
  children,
}: {
  search?: SearchAnswers;
  message: Message;
  children: ReactNode;
}) {
  if (!search || message.type !== "ai") return children;
  const key = message.id ?? message;
  const evidence = search.evidence.get(key);
  if (!evidence)
    return (
      <WebSourcesContext.Provider
        value={{ threadId: search.threadId, urls: noSources }}
      >
        {children}
      </WebSourcesContext.Provider>
    );
  return (
    <EvidenceAnswer
      search={search}
      evidence={evidence}
      showImages={evidence.imageOwner === key}
    >
      {children}
    </EvidenceAnswer>
  );
}
