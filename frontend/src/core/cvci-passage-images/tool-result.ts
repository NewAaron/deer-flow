import type { Message } from "@langchain/langgraph-sdk";
import { z } from "zod";

export const CVCI_PASSAGE_IMAGES_TOOL = "cvci_get_passage_images";
export const passageImageTypes = ["OVERVIEW", "CLOSE_UP", "PLATE"] as const;
export type PassageImageType = (typeof passageImageTypes)[number];

const imageSlot = z.object({
  imageType: z.enum(passageImageTypes),
  storageType: z.enum(["LOCAL", "LINK"]),
});

const passageImages = z.object({
  version: z.literal(1),
  cardId: z.string().regex(/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/),
  checkpointName: z.string().max(512).nullable(),
  occurredAt: z.iso.datetime({ offset: true }),
  images: z
    .array(imageSlot)
    .min(1)
    .max(3)
    .refine(
      (items) =>
        new Set(items.map((item) => item.imageType)).size === items.length,
    ),
});

export type CvciPassageImages = z.infer<typeof passageImages>;
export type CvciPassageImageSlot = z.infer<typeof imageSlot>;

export function readCvciPassageImages(
  message: Message,
): CvciPassageImages | null {
  if (message.type !== "tool" || message.name !== CVCI_PASSAGE_IMAGES_TOOL) {
    return null;
  }
  const parsed = passageImages.safeParse(
    message.additional_kwargs?.cvci_passage_images,
  );
  return parsed.success ? parsed.data : null;
}
