import { renderToStaticMarkup } from "react-dom/server";
import { expect, test } from "vitest";
import { GuideStepCard } from "./GuideSteps";

test("shows guide directions, coordinates and live quest state without marking other instructions complete", () => {
  const html = renderToStaticMarkup(<GuideStepCard guideUrl="https://ganymede-app.com/guides/2"
    step={{ number: 12, coords: [1, -23], area: "Astrub", lines: [
      { text: "Parlez au gardien.", quest: "Enquête", quest_id: 7, phase: "in_progress", checklist: false, has_image: true,
        references: [], highlights: ["gardien"] },
      { text: "Allez en [2,-23].", quest: null, quest_id: null, phase: null, checklist: false, has_image: false, references: [] },
    ] }}
    progress={{ total: 2, completed: 1, active: [7], completed_ids: [4], percent: 50 }}
    current={{ number: 12, quest_id: 7, matches_location: true }} />);
  expect(html).toContain("Current location");
  expect(html).toContain("Active quest");
  expect(html).toContain("Copy coordinates [1, -23]");
  expect(html).toContain("<mark>gardien</mark>");
  expect(html).toContain("View reference image");
  expect(html).not.toContain('data-quest-state="done"');
});
