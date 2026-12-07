import type { Message } from "@langchain/langgraph-sdk";

const MAP_TOOL = "cvci_present_trajectory_map";
const MAP_ID = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;

export function readCvciMapId(message: Message): string | null {
  if (message.type !== "tool" || message.name !== MAP_TOOL) return null;
  return readMapId(message, 1);
}

export function readAnswerMapId(message: Message): string | null {
  if (message.type !== "ai") return null;
  return readMapId(message, 2);
}

function readMapId(message: Message, version: 1 | 2): string | null {
  const metadata: unknown = message.additional_kwargs?.cvci_map;
  if (typeof metadata !== "object" || !metadata) return null;
  if (!("version" in metadata) || metadata.version !== version) return null;
  if (!("mapId" in metadata) || typeof metadata.mapId !== "string") return null;
  return MAP_ID.test(metadata.mapId) ? metadata.mapId : null;
}
