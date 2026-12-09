import { describe, expect, it } from "vitest";
import { goalAtlasDestination } from "./atlasDestination";
import type { AgentGoalStatus } from "./protocol";

describe("atlas goal destination", () => {
  it("prefers the active quest subgoal and hides stopped goals", () => {
    const status = { active: true, run: { job_spec: {
      regional_target_map: 12, quest_subgoal: { regional_target_map: 34 },
    } } } as AgentGoalStatus;
    expect(goalAtlasDestination(status)).toBe(34);
    expect(goalAtlasDestination({ ...status, active: false })).toBeNull();
  });
  it("uses an active navigation action when no regional target exists", () => {
    const status = { active: true, run: { last_action: { action: "navigate_to_map", args: { map_id: 56 } } } } as AgentGoalStatus;
    expect(goalAtlasDestination(status)).toBe(56);
  });
});
