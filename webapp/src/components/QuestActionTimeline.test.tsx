import { expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import type { AgentGoalStatus, QuestProgressStatus } from "../protocol";
import { QuestActionTimeline } from "./QuestActionTimeline";

it("renders confirmed actions, the live reply, and the next objective with its destination", () => {
  const run: NonNullable<AgentGoalStatus["run"]> = {
    account_id: 0, goal: "Complete the quest", state: "waiting_confirmation",
    steps: 2, last_narration: null, last_action: null, error: null, updated_at: 20,
    confirmed_quest_actions: [{ label: "Talk to the keeper", at: 19 }],
    current_quest_action: "Reply “Accept the job”",
  };
  const progress: QuestProgressStatus = {
    source: "game", goal: run.goal, current_action_id: "delivery", quests: [],
    timeline_coordinates: { "123": [5, -19] },
    actions: [{ id: "delivery", quest_id: 1, step_id: 2, label: "Deliver the parcel", status: "doing", map_id: 123 }],
  };
  const html = renderToStaticMarkup(<QuestActionTimeline run={run} progress={progress} mapId={321} detail="Waiting for the game" />);
  expect(html).toMatch(/quest-timeline-step done.*Talk to the keeper.*quest-timeline-step current.*aria-current="step".*Reply “Accept the job”.*quest-timeline-step next.*Deliver the parcel.*At \[5, -19\]/);
});

it("shows travel under the live objective even when the preview prefers another quest", () => {
  const run: NonNullable<AgentGoalStatus["run"]> = {
    account_id: 0, goal: "Complete the achievement", state: "waiting_confirmation",
    steps: 3, last_narration: null, last_action: { action: "navigate_to_map", args: { map_id: 123 } },
    error: null, updated_at: 20,
    current_quest_action: "Go to [2, -16]",
    job_spec: { quest_objective_focus: { quest_id: 2009, objective_id: 13888, label: "Aller voir Setsinbol" } },
  };
  const progress: QuestProgressStatus = {
    source: "game", goal: run.goal, current_action_id: "delivery", quests: [],
    timeline_coordinates: { "123": [2, -16], "456": [5, -22] },
    actions: [
      { id: "delivery", quest_id: 1, step_id: 2, label: "Déjeuner à la fourchette · Ramener à Chazino : x2 Poire de Pissenlit", status: "doing", map_id: 456 },
      { id: "setsinbol", quest_id: 2009, step_id: 2631, objective_id: 13888, label: "Conseil de classe · Aller voir Setsinbol", status: "will_do", map_id: 123 },
      { id: "follow-up", quest_id: 2009, step_id: 2631, objective_id: 13889, label: "Conseil de classe · Follow-up", status: "will_do", map_id: 456 },
    ],
  };
  const html = renderToStaticMarkup(<QuestActionTimeline run={run} progress={progress} mapId={321}
    detail="waiting for Dofus to confirm navigate to map" />);
  expect(html).toMatch(/aria-current="step".*Conseil de classe · Aller voir Setsinbol.*Go to \[2, -16\].*Waiting for map arrival.*quest-timeline-step next.*Conseil de classe · Follow-up.*At \[5, -22\]/);
  expect(html).not.toContain("Ramener à Chazino");
  expect(html.match(/Aller voir Setsinbol/g)).toHaveLength(1);
  expect(html).not.toContain("Go to [5, -22]");
});

it("displays the current quest's remaining actions in quest order, including actions outside the preview", () => {
  const run: NonNullable<AgentGoalStatus["run"]> = {
    account_id: 0, goal: "Complete the achievement", state: "running",
    steps: 3, last_narration: null, last_action: null, error: null, updated_at: 20,
    job_spec: { quest_objective_focus: { quest_id: 1976, objective_id: 1, label: "Find the tourists" } },
  };
  const steps = ["Find the tourists", "Talk to Joséphine", "Defend the tourists",
    "Escort the tourists", "Report back", "Talk to Kerubim"].map((label, index) => ({
    id: `objective-${index + 1}`, objective_id: index + 1, quest_id: 1976, step_id: 2, label, status: "will_do" as const,
  }));
  const progress: QuestProgressStatus = {
    source: "game", goal: run.goal, current_action_id: "other",
    quests: [{ quest_id: 1976, name: "Six pieds sous terre", edges: [],
      nodes: steps.map(step => ({ id: step.id, label: step.label, kind: "objective", status: "planned" })) }],
    actions: [{ id: "other", quest_id: 10, step_id: 3, label: "Another quest", status: "doing" }, ...steps.slice().reverse()],
  };
  const html = renderToStaticMarkup(<QuestActionTimeline run={run} progress={progress} detail="Runner" />);
  expect(html).toMatch(/Find the tourists.*Talk to Joséphine.*Defend the tourists.*Escort the tourists.*Report back.*1 more in this quest.*Talk to Kerubim/);
  expect(html).not.toContain("Another quest");
});
