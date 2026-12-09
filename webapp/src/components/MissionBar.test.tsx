import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import type { AgentGoalStatus } from "../protocol";
import { MissionBar } from "./MissionBar";

const callbacks = { onOpen: () => {}, onPause: () => {}, onResume: () => {} };

describe("MissionBar", () => {
  it("keeps the goal, live activity and confirmed counters visible", () => {
    const status = { active: true, llm_active: false, activity: { state: "waiting", detail: "Waiting for the next turn" },
      run: { account_id: 0, goal: "Reach level 40", state: "waiting_confirmation", steps: 4,
        job_spec: { stats: { wins: 3, fight_xp: 400, fight_xp_records: 2 } } } } as AgentGoalStatus;
    const html = renderToStaticMarkup(<MissionBar status={status} {...callbacks} />);
    expect(html).toContain("Reach level 40");
    expect(html).toContain("Waiting for the next turn");
    expect(html).toContain("400");
    expect(html).toContain("Pause");
    expect(html).not.toContain("LLM …");
  });

  it("labels an active model request separately from the runner", () => {
    const status = { active: true, llm_active: true, activity: { state: "thinking", detail: "LLM …" },
      run: { account_id: 0, goal: "Complete Chacha Blues", state: "running", steps: 4 } } as AgentGoalStatus;
    expect(renderToStaticMarkup(<MissionBar status={status} {...callbacks} />)).toContain("LLM …");
  });

  it("offers resume for a paused goal", () => {
    const status = { active: false, run: { account_id: 0, goal: "Farm wheat", state: "paused", steps: 1 } } as AgentGoalStatus;
    expect(renderToStaticMarkup(<MissionBar status={status} {...callbacks} />)).toContain("Resume");
  });
});
