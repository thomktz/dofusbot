import { describe, expect, it } from "vitest";
import { resourceDetails } from "./WorldMapPanel";

describe("world map resource details", () => {
  it("uses the nested protocol resource name and distinguishes harvested nodes", () => {
    expect(resourceDetails({ resource_name: "Blé", resource_id: 289, icon_id: 42, state: 0 })).toEqual({ name: "Blé", iconId: 42, depleted: false });
    expect(resourceDetails({ resource_name: "Blé", resource_id: 289, state: 1 })).toEqual({ name: "Blé", iconId: undefined, depleted: true });
    expect(resourceDetails({ resource_name: "Blé", resource_id: 289 })).toEqual({ name: "Blé", iconId: undefined, depleted: false });
    expect(resourceDetails({ state: 1 }).depleted).toBe(false);
  });
});
