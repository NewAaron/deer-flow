import type { Message } from "@langchain/langgraph-sdk";
import { z } from "zod";

const videoCard = z.object({
  version: z.literal(1),
  deviceId: z.uuid(),
  cardId: z.uuid(),
  channels: z.array(z.string().regex(/^[A-Za-z0-9_.:-]{1,120}$/)).min(1),
});
export type DeviceVideo = z.infer<typeof videoCard>;

export function readDeviceVideo(message: Message) {
  if (message.type !== "tool" || message.name !== "cvci_preview_device_video")
    return null;
  const result = videoCard.safeParse(
    message.additional_kwargs?.cvci_device_video,
  );
  return result.success ? result.data : null;
}
