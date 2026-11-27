import type { Message } from "@langchain/langgraph-sdk";
import { describe, expect, it } from "@rstest/core";

import type { CvciMapData, CvciMapPoint } from "@/core/cvci-map/api";
import { readCvciMapId } from "@/core/cvci-map/tool-result";
import { prepareTrajectoryView } from "@/core/cvci-map/trajectory-map";
import { getMessageGroups } from "@/core/messages/utils";

const mapId = "5e57bfa0-5404-4730-8a75-41120fd5f556";
const result = {
  type: "tool",
  name: "cvci_present_trajectory_map",
  id: "map-result",
  tool_call_id: "map-call",
  content: "The interactive trajectory map is ready.",
  additional_kwargs: { cvci_map: { version: 1, mapId } },
} satisfies Message;

describe("CVCI trajectory message", () => {
  it("recognizes the versioned metadata from the map tool only", () => {
    expect(readCvciMapId(result)).toBe(mapId);
    expect(readCvciMapId({ ...result, name: "write_file" })).toBeNull();
    expect(readCvciMapId({ ...result, additional_kwargs: {} })).toBeNull();
    expect(
      readCvciMapId({
        ...result,
        additional_kwargs: { cvci_map: { version: 2, mapId } },
      }),
    ).toBeNull();
    expect(
      readCvciMapId({
        ...result,
        additional_kwargs: { cvci_map: { version: 1, mapId: "../other" } },
      }),
    ).toBeNull();
  });

  it("renders a replayed map once while keeping the tool and sibling in processing", () => {
    const invocation = {
      type: "ai",
      id: "invocation",
      content: "",
      tool_calls: [
        { id: "map-call", name: result.name, args: {} },
        { id: "sibling-call", name: "read_file", args: {} },
      ],
    } satisfies Message;
    const sibling = {
      type: "tool",
      id: "sibling",
      name: "read_file",
      tool_call_id: "sibling-call",
      content: "Done",
    } satisfies Message;
    const groups = getMessageGroups([
      invocation,
      result,
      { ...result },
      sibling,
    ]);
    expect(groups.map(({ type }) => type)).toEqual([
      "assistant:processing",
      "assistant:cvci-map",
    ]);
    expect(groups[0]?.messages).toEqual([invocation, result, sibling]);
    expect(groups[1]).toMatchObject({ mapId, messages: [result] });
  });
});

describe("CVCI trajectory geometry", () => {
  const config = {
    available: true,
    provider: "AMAP",
    browserKey: "0".repeat(32),
    securityProxyPath: "/_AMapService",
    validatedBounds: [118, 27, 123, 31.5],
  } satisfies CvciMapData["config"];

  function point(longitude: number, startsSegment = false): CvciMapPoint {
    return {
      longitude,
      latitude: 29.14,
      startsSegment,
      speedKmh: null,
      eventTime: "2026-10-19T03:00:00Z",
    };
  }

  it("projects once and never bridges a segment boundary or unsupported point", () => {
    const points = [
      point(119.1, true),
      point(119.2),
      point(116),
      point(119.3),
      point(119.4),
      point(119.5, true),
    ];
    const view = prepareTrajectoryView({ points, config });
    expect(view.points.map(({ longitude }) => longitude)).toEqual([
      119.1, 119.2, 119.3, 119.4, 119.5,
    ]);
    expect(view.paths).toEqual([
      view.positions.slice(0, 2),
      view.positions.slice(2, 4),
    ]);
    expect(view.positions[0]).not.toEqual([119.1, 29.14]);
  });
});
