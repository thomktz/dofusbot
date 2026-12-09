import { renderToStaticMarkup } from "react-dom/server";
import { expect, test } from "vitest";
import { ProfessionPlanner } from "./ProfessionPlanner";
import type { ProfessionPlan } from "../protocol";

test("shows current dependency and distinguishes estimated costs from unknown XP", () => {
  const plan: ProfessionPlan = {
    state: "planned", region: "Incarnam", bank_stock_evidence: "previous_visit",
    targets: [{ job_id: 28, name: "Paysan", level: 1, target_level: 5, xp_to_next: 20, state: "pending" }],
    batch: {
      job_id: 28, kind: "craft", name: "Pain", quantity: 1, xp: null,
      xp_estimate: { xp_per_unit: null, samples: 0, evidence: "unknown" }, seconds: 50, peak_pods: 12, map_hops: 5,
      ingredients: [{ item_id: 289, name: "Blé", quantity: 3, bag: 1, bank: 2 }],
      steps: [
        { type: "withdraw", items: [{ item_id: 289, name: "Blé", quantity: 3 }], location: { evidence: "bank_observation" } },
        { type: "craft", item_id: 468, name: "Pain", quantity: 1, location: { map_id: 42, evidence: "historical_workshop" } },
      ],
    },
  };
  const html = renderToStaticMarkup(<ProfessionPlanner jobs={[{ job_id: 28, level: 2, xp: 15, xp_floor: 10, xp_next: 22 }]} connected canStart={false}
    active={{ revision: 3, plan }} currentStep={0} onStart={async () => false} />);
  expect(html).toContain("Paysan");
  expect(html).toContain("7 XP to next level");
  expect(html).toContain("XP unknown");
  expect(html).toContain("~50s");
  expect(html).toContain("Current · ");
  expect(html).toContain("previous bank observation");
  expect(html).toContain("Plan 3");
});
