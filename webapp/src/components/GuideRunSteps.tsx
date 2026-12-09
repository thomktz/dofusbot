import { useEffect, useState } from "react";
import type { AgentGoalStatus } from "../protocol";
import { GuideStepCard, type GuideDetail } from "./GuideSteps";

export function guideIdForRun(run: AgentGoalStatus["run"]): number | undefined {
  const selected = run?.job_spec?.guide_goal?.id;
  if (selected) return selected;
  const url = run?.job_spec?.guide_context?.guide?.url;
  const match = url?.match(/^https:\/\/ganymede-app\.com\/guides\/(\d+)(?:[?#]|$)/);
  return match ? Number(match[1]) : undefined;
}

export function GuideRunSteps({ guideId, mapId, revision, onOpen }: {
  guideId: number; mapId?: number | null; revision?: string | null; onOpen: () => void;
}) {
  const [guide, setGuide] = useState<GuideDetail | null>(null);
  const [error, setError] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    fetch(`/api/agent/guide-library/${guideId}`, { signal: controller.signal }).then(response => {
      if (!response.ok) throw new Error("Guide unavailable");
      return response.json();
    }).then((detail: GuideDetail) => {
      if (!controller.signal.aborted) { setGuide(detail); setError(false); }
    }).catch(() => { if (!controller.signal.aborted) setError(true); });
    return () => controller.abort();
  }, [guideId, mapId, revision]);

  const selected = guide?.id === guideId ? guide : null;
  const step = selected?.steps.find(row => row.number === selected?.current_stop?.number);
  return <details className="guide-run" aria-label="Current walkthrough">
    <summary>Walkthrough reference {step && <span>Step {step.number}</span>}</summary>
    {selected && step && <ol className="guide-route"><GuideStepCard step={step} guideUrl={selected.url}
      progress={selected.progress} current={selected.current_stop ?? undefined} /></ol>}
    {error && <p className="dim small">Walkthrough unavailable.</p>}
    <button className="btn small" type="button" onClick={onOpen}>Open guide ↗</button>
  </details>;
}
