import { describe, expect, it } from "vitest";
import { atlasSearchText, atlasSightingTime, latestResourceSighting } from "./MapAtlasPanel";

describe("atlas search", () => {
  it("matches French names without requiring accents or matching case", () => {
    expect(atlasSearchText("Blé des Pâturages")).toContain(atlasSearchText("BLE"));
    expect(atlasSearchText("Blé des Pâturages")).toContain(atlasSearchText("paturages"));
  });
  it("does not display an invented time for missing sightings", () => {
    expect(atlasSightingTime()).toBe("time unknown");
    expect(atlasSightingTime(0)).toBe("time unknown");
  });
  it("chooses the latest observation for the requested resource", () => {
    const sightings = [{ item_id: 2, element_id: 10, server_id: 7, state: 0, last_seen: 10 },
      { item_id: 2, element_id: 11, server_id: 8, state: 1, last_seen: 20 },
      { item_id: 3, element_id: 12, server_id: 7, state: 0, last_seen: 30 }];
    expect(latestResourceSighting(sightings, 2)).toEqual(sightings[1]);
    expect(latestResourceSighting(sightings, 4)).toBeUndefined();
  });
});
