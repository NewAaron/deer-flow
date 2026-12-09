import type { Message } from "@langchain/langgraph-sdk";
import { describe, expect, it } from "@rstest/core";

import { mapLayers } from "@/core/cvci-map/answer-map";
import type { AnswerMapData, LngLat, MapFeature } from "@/core/cvci-map/api";
import {
  getBranchableAssistantGroupIds,
  getMessageGroups,
} from "@/core/messages/utils";

const config: NonNullable<AnswerMapData["config"]> = {
  available: true,
  provider: "AMAP",
  browserKey: "1".repeat(32),
  securityProxyPath: "/_AMapService",
  validatedBounds: [118, 27, 123, 31.5],
};
function point(
  id: string,
  coordinates: LngLat,
  coordinateSystem: MapFeature["coordinateSystem"] = "WGS84",
): MapFeature {
  return {
    id,
    label: id,
    coordinateSystem,
    geometry: { type: "Point", coordinates },
  };
}
const hangzhou = point("hangzhou", [120.1551, 30.2741]),
  london = point("london", [-0.1278, 51.5074]);
const cardId = "11111111-2222-4333-8444-555555555555";

describe("answer maps", () => {
  it("anchors exactly one v2 card to a settled answer without disturbing branch or streaming actions", () => {
    const msg: Message = {
      type: "ai",
      id: "answer",
      content: "Here",
      additional_kwargs: { cvci_map: { version: 2, mapId: cardId } },
    };
    const messages: Message[] = [
      { type: "human", id: "q", content: "where?" },
      msg,
    ];
    const settled = getMessageGroups(messages);
    expect(settled.map((g) => g.type)).toEqual(["human", "assistant"]);
    expect(settled[1]).toMatchObject({ answerMapId: cardId });
    expect(getBranchableAssistantGroupIds(settled, false).has("answer")).toBe(
      true,
    );
    expect(
      getMessageGroups(messages, { isCurrentTurnLoading: true }).some(
        (g) => "answerMapId" in g,
      ),
    ).toBe(false);
    expect(
      getMessageGroups([...messages, { ...msg, id: "copy" }]).filter(
        (g) => "answerMapId" in g,
      ),
    ).toHaveLength(1);
    for (const bad of [
      { version: 1, mapId: cardId },
      { version: 2, mapId: "../other" },
    ]) {
      expect(
        getMessageGroups([
          { ...msg, additional_kwargs: { cvci_map: bad } },
        ]).some((g) => "answerMapId" in g),
      ).toBe(false);
    }
  });
  it("projects a Zhejiang WGS84 point once and preserves already-native GCJ02", () => {
    const layers = mapLayers(
      {
        schemaVersion: 2,
        config,
        omittedCount: 0,
        features: [hangzhou, london, point("native", [116.4, 39.9], "GCJ02")],
      },
      config,
    );
    expect(layers.features.map((f) => f.id)).toEqual(["hangzhou", "native"]);
    expect(layers.features[0]!.kind).toBe("point");
    const local = layers.features[0]!.geometry.coordinates as LngLat;
    expect(local[0]).toBeCloseTo(120.1598, 3);
    expect(local[1]).toBeCloseTo(30.2718, 3);
    expect(layers.features[1]!.geometry.coordinates).toEqual([116.4, 39.9]);
    expect(layers.unavailable).toBe(1);
  });
  it("omits a route and fence crossing the validated WGS84 boundary without drawing partial shapes", () => {
    const route: MapFeature = {
      ...london,
      id: "route",
      geometry: {
        type: "LineString",
        coordinates: [
          [120, 30],
          [125, 31],
        ],
      },
    };
    const area: MapFeature = {
      ...london,
      id: "area",
      geometry: {
        type: "Polygon",
        coordinates: [
          [
            [119, 29],
            [126, 29],
            [120, 30],
            [119, 29],
          ],
        ],
      },
    };
    const layers = mapLayers(
      {
        schemaVersion: 2,
        config,
        omittedCount: 1,
        features: [route, area, point("native", [116.4, 39.9], "GCJ02")],
      },
      config,
    );
    expect(layers.features.map((feature) => feature.id)).toEqual(["native"]);
    expect(layers.unavailable).toBe(3);
  });
});
