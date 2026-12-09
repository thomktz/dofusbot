import { useState } from "react";

export type GuideLine = {
  text: string; quest: string | null; quest_id: number | null; phase: string | null;
  checklist: boolean; has_image: boolean; references: { guide_id: number; step: number }[];
  highlights?: string[];
};
export type GuideStep = { number: number; coords: [number, number] | null; area: string | null; lines: GuideLine[] };
export type GuideStop = { number: number; quest_id: number; matches_location: boolean };
export type GuideProgress = { total: number; completed: number; active: number[]; completed_ids: number[]; activated_only_ids?: number[]; percent: number | null };
export type GuideDetail = {
  id: number; name: string; title: string; url: string; description: string; regions: string[];
  successes: string[]; quests: { id: number; name: string }[]; unmapped: string[]; linked_guides: number[];
  progress: GuideProgress; next_quest?: { id: number; name?: string };
  steps: GuideStep[]; current_stop?: GuideStop | null;
};

const PAGE = 10;

function instructionText(line: GuideLine) {
  const highlights = (line.highlights ?? []).filter(Boolean).map(value => value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  const pattern = new RegExp(`(\\[\\s*-?\\d+\\s*,\\s*-?\\d+\\s*\\]${highlights.length ? "|" + highlights.join("|") : ""})`, "gi");
  return line.text.split(pattern).map((part, index) => index % 2 === 0 ? part
    : <mark key={index} className={part.startsWith("[") ? "coordinates" : undefined}>{part}</mark>);
}

export function GuideSteps({ guide, progress, onLinked, jumpTo }: {
  guide: GuideDetail; progress: GuideProgress; onLinked?: (id: number, step?: number) => void; jumpTo?: number;
}) {
  const [offset, setOffset] = useState<number | null>(null);
  const [following, setFollowing] = useState(jumpTo === undefined);
  const preferred = following ? guide.current_stop?.number : jumpTo;
  const preferredIndex = preferred == null ? 0 : Math.max(0, guide.steps.findIndex(step => step.number === preferred));
  const tail = Math.max(0, guide.steps.length - PAGE);
  const first = Math.min(tail, offset ?? Math.max(0, preferredIndex - 2));
  if (!guide.steps.length) return <p className="dim">This guide has no walkthrough steps to display.</p>;
  return <section className="guide-steps" aria-label="Walkthrough steps">
    <div className="guide-step-toolbar">
      <span>{first + 1}–{Math.min(first + PAGE, guide.steps.length)} / {guide.steps.length} steps</span>
      <div>
        {guide.current_stop && <button className="btn small" onClick={() => { setFollowing(true); setOffset(null); }}>Current stop</button>}
        <button className="btn small" aria-label="Previous guide steps" disabled={first === 0} onClick={() => setOffset(Math.max(0, first - PAGE))}>‹</button>
        <button className="btn small" aria-label="Next guide steps" disabled={first === tail} onClick={() => setOffset(first + PAGE)}>›</button>
      </div>
    </div>
    <ol className="guide-route">
      {guide.steps.slice(first, first + PAGE).map(step =>
        <GuideStepCard key={step.number} step={step} guideUrl={guide.url} progress={progress}
          current={guide.current_stop?.number === step.number ? guide.current_stop : undefined} onLinked={onLinked} />)}
    </ol>
  </section>;
}

export function GuideStepCard({ step, guideUrl, progress, current, onLinked }: {
  step: GuideStep; guideUrl: string; progress: GuideProgress; current?: GuideStop;
  onLinked?: (id: number, step?: number) => void;
}) {
  const [coordinateStatus, setCoordinateStatus] = useState("");
  const tagged = [...new Set(step.lines.flatMap(line => line.quest_id == null ? [] : [line.quest_id]))];
  const done = tagged.length > 0 && tagged.every(id => progress.completed_ids.includes(id));
  const source = `${guideUrl}?page=${step.number}&stepsPerPage=1`;
  const coordinates = step.coords && `[${step.coords.join(", ")}]`;
  async function copyCoordinates() {
    if (!coordinates) return;
    try { await navigator.clipboard.writeText(coordinates); setCoordinateStatus("Copied"); }
    catch { setCoordinateStatus("Copy unavailable"); }
  }
  return <li className={`guide-stop ${current ? "current" : done ? "confirmed" : ""}`} aria-current={current ? "step" : undefined}>
    <span className="guide-stop-marker" title={done ? "Tagged quests complete" : `Guide step ${step.number}`}>{current ? "◆" : done ? "✓" : step.number}</span>
    <article>
      <header className="guide-stop-heading">
        <div><strong>Step {step.number}</strong>{coordinates && <button className="guide-coordinates" aria-label={`Copy coordinates ${coordinates}`} onClick={() => void copyCoordinates()}>{coordinates}</button>}
          {coordinateStatus && <span className="dim" role="status">{coordinateStatus}</span>}
          {step.area && <span className="dim">{step.area}</span>}</div>
        {current ? <span className="guide-stop-state">{current.matches_location ? "Current location" : "Suggested stop"}</span>
          : done ? <span className="guide-stop-state">Tagged quests done</span> : null}
      </header>
      <ul className="guide-instructions">
        {step.lines.map((line, index) => {
          const confirmed = line.quest_id != null && progress.completed_ids.includes(line.quest_id);
          const active = line.quest_id != null && progress.active.includes(line.quest_id);
          const focused = active && current?.quest_id === line.quest_id;
          return <li key={index} data-quest-state={confirmed ? "done" : active ? "active" : undefined}>
            {line.quest && line.quest !== step.lines[index - 1]?.quest && <span className={`guide-instruction-quest${focused ? " focused" : ""}`}>{line.quest}{focused && <small>Active quest</small>}</span>}
            {line.text && <span className={line.checklist ? "guide-checklist-line" : undefined}>{instructionText(line)}</span>}
            {line.has_image && <a className="guide-landmark" href={source} target="_blank" rel="noreferrer">View reference image ↗</a>}
            {line.references.map((link, refIndex) => onLinked
              ? <button className="guide-inline-link" key={refIndex} onClick={() => onLinked(link.guide_id, link.step)}>Open linked step {link.step} ↗</button>
              : <a className="guide-inline-link" key={refIndex} href={`https://ganymede-app.com/guides/${link.guide_id}?page=${link.step}&stepsPerPage=1`} target="_blank" rel="noreferrer">Linked step {link.step} ↗</a>)}
          </li>;
        })}
      </ul>
    </article>
  </li>;
}
