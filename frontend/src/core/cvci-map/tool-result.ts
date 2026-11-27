import type { Message } from "@langchain/langgraph-sdk";

const MAP_TOOL = "cvci_present_trajectory_map";
const MAP_ID = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;

export function readCvciMapId(message: Message): string | null {
  if (message.type !== "tool" || message.name !== MAP_TOOL) return null;
  const metadata: unknown = message.additional_kwargs?.cvci_map;
  if (typeof metadata !== "object" || !metadata) return null;
  if (!("version" in metadata) || metadata.version !== 1) return null;
  if (!("mapId" in metadata) || typeof metadata.mapId !== "string") return null;
  return MAP_ID.test(metadata.mapId) ? metadata.mapId : null;
}
