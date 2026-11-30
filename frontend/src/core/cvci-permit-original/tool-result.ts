import type { Message } from "@langchain/langgraph-sdk";
import { z } from "zod";

export const CVCI_PERMIT_ORIGINAL_TOOL = "cvci_get_permit_original";

const permitOriginal = z.object({
  version: z.literal(1),
  documentId: z.string().regex(/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/),
  permitKind: z.enum(["TRANSPORT", "DISPOSAL"]),
  permitCode: z.string().max(240),
  filename: z
    .string()
    .max(240)
    .refine((name) => name.trim().length > 0 && !/[\p{Cc}/\\]/u.test(name)),
  mediaType: z.enum(["application/pdf", "image/png", "image/jpeg"]),
  sizeBytes: z
    .number()
    .int()
    .min(1)
    .max(20 * 1024 * 1024),
});

export type CvciPermitOriginal = z.infer<typeof permitOriginal>;

export function readCvciPermitOriginal(
  message: Message,
): CvciPermitOriginal | null {
  if (message.type !== "tool" || message.name !== CVCI_PERMIT_ORIGINAL_TOOL) {
    return null;
  }
  const parsed = permitOriginal.safeParse(
    message.additional_kwargs?.cvci_permit_original,
  );
  return parsed.success ? parsed.data : null;
}
