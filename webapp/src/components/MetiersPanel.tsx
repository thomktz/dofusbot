import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import type { AgentGoalStatus, NetworkJob } from "../protocol";
import { Panel } from "./ui";

type Job = { job_id: number; name: string; level: number | null; xp: number | null; xp_floor: number | null; xp_next: number | null };
type Status = { character_id: number | null; character_name: string | null; inventory_observed: boolean; jobs: Job[] };
type Guide = Status & {
  targets: { job_id: number; name: string; level: number; target_level: number; projected_level: number }[];
  inventory_used: { item_id: number; name: string; used: number; in_bag: number }[];
  bands: { start: number; end: number; guide: string; bank: string | null }[];
  preference_source: string | null;
};

const endpoint = "/api/agent/professions/guide";
const formatNumber = new Intl.NumberFormat("fr-FR").format;

async function load<T>(options?: RequestInit): Promise<T> {
  const response = await fetch(endpoint, options);
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Guide unavailable.");
  return data as T;
}

function guideText(text: string) {
  return text.split(/(\*\*[^*]+\*\*|`[^`]+`|\[[^\]]+\]\(https:\/\/[^)]+\))/g).map((part, index) => {
    if (part.startsWith("**") && part.endsWith("**")) return <strong key={index}>{part.slice(2, -2)}</strong>;
    if (part.startsWith("`") && part.endsWith("`")) return <code key={index}>{part.slice(1, -1)}</code>;
    const link = part.match(/^\[([^\]]+)\]\((https:\/\/[^)]+)\)$/);
    if (link) return <a key={index} href={link[2]} target="_blank" rel="noreferrer">{link[1]}</a>;
    return part;
  });
}

function GuideSteps({ source }: { source: string }) {
  return <div className="metiers-steps">{source.split("\n").filter(line => line.trim()).map((line, index) => {
    if (/^#{1,3} /.test(line)) return <h3 key={index}>{guideText(line.replace(/^#+ /, ""))}</h3>;
    if (line.startsWith("- [ ] ")) return <label className="metiers-step" key={index}><input type="checkbox" /><span>{guideText(line.slice(6))}</span></label>;
    if (line.startsWith("- ")) return <p className="metiers-bullet" key={index}>• {guideText(line.slice(2))}</p>;
    return <p key={index}>{guideText(line)}</p>;
  })}</div>;
}

export function MetiersPanel({ liveJobs, characterId, goalStatus }: {
  liveJobs: NetworkJob[]; characterId?: number | null; goalStatus?: AgentGoalStatus;
}) {
  const [status, setStatus] = useState<Status>();
  const [targets, setTargets] = useState<Record<number, string>>({});
  const [guide, setGuide] = useState<Guide>();
  const [bandIndex, setBandIndex] = useState(0);
  const [view, setView] = useState<"guide" | "bank">("guide");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    const abort = new AbortController();
    load<Status>({ signal: abort.signal }).then(setStatus).catch(failure => {
      if (!abort.signal.aborted) setError(failure instanceof Error ? failure.message : "Could not load métiers.");
    });
    return () => abort.abort();
  }, []);

  const jobs = (status?.jobs ?? []).map(job => {
    const live = status?.character_id === characterId ? liveJobs.find(row => row.job_id === job.job_id && row.level != null) : undefined;
    return live ? { ...job, level: live.level, xp: live.xp, xp_floor: live.xp_floor, xp_next: live.xp_next } : job;
  }).sort((a, b) => a.name.localeCompare(b.name, "fr"));
  const selected = jobs.filter(job => targets[job.job_id]?.trim() && job.level != null);
  const band = guide?.bands[bandIndex];
  const liveGoal = goalStatus?.run?.job_spec;
  const progression = liveGoal?.profession_goal ?? liveGoal?.then_professions;
  const subgoal = liveGoal?.quest_subgoal;
  const gathering = progression && subgoal?.target_kind === "resource" ? subgoal.requirements : undefined;
  const batch = progression?.plan?.batch;

  async function makeGuide(event: FormEvent) {
    event.preventDefault();
    if (!status || status.character_id == null || !selected.length) return;
    setBusy(true);
    setError("");
    setGuide(undefined);
    try {
      const result = await load<Guide>({
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ character_id: String(status.character_id),
          targets: selected.map(job => ({ job_id: job.job_id, level: Number(targets[job.job_id]) })) }),
      });
      setGuide(result);
      setBandIndex(0);
      setView("guide");
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Could not make a guide.");
    } finally { setBusy(false); }
  }

  function download() {
    if (!guide) return;
    const text = guide.bands.flatMap(stage => [stage.guide, stage.bank].filter(Boolean)).join("\n\n");
    const url = URL.createObjectURL(new Blob([text], { type: "text/markdown;charset=utf-8" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = "guide-metiers.md";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  return <div className="metiers-workspace">
    {progression && <Panel title="Guide en cours" right={<span className="tag">{subgoal?.region ?? progression.region}</span>}>
      <div className="metiers-plan">
        <div className="dim small">{goalStatus?.activity?.detail}</div>
        {batch && <strong>{batch.name} × {formatNumber(batch.quantity)}</strong>}
        {gathering?.length ? <div className="quest-preparation-items" aria-label="Ressources à récolter">
          {gathering.map(item => <div key={item.item_id} className={item.missing === 0 ? "complete" : ""}>
            <span>{item.resource}</span>
            <b>{formatNumber(item.have)} / {formatNumber(item.target_quantity)}</b>
            <small>{item.missing ? `${formatNumber(item.missing)} à récolter` : "Terminé"}</small>
          </div>)}
        </div> : null}
      </div>
    </Panel>}
    <Panel title="Métiers" right={status?.character_name && <span className="tag">{status.character_name}</span>}>
      <form className="metiers-form" onSubmit={makeGuide}>
        <div className="metiers-grid">{jobs.map(job => {
          const span = (job.xp_next ?? 0) - (job.xp_floor ?? 0);
          const xp = job.xp != null && span > 0 ? Math.max(0, Math.min(1, (job.xp - (job.xp_floor ?? 0)) / span)) : null;
          return <div className="metiers-job" key={job.job_id}>
            <div className="metiers-job-title"><strong>{job.name}</strong><span className="mono">{job.level == null ? "—" : `Lv ${job.level}`}</span></div>
            <progress aria-label={`${job.name} XP progress`} max={1} value={job.level === 200 ? 1 : xp ?? 0} />
            <label>Target <input aria-label={`${job.name} target level`} inputMode="numeric" min="1" max="200" type="number" placeholder="—"
              disabled={busy || job.level == null} value={targets[job.job_id] ?? ""}
              onChange={event => {
                setTargets({ ...targets, [job.job_id]: event.target.value });
                setGuide(undefined);
              }} /></label>
          </div>;
        })}</div>
        <div className="metiers-bar">
          <span className="dim small">{!status ? "Loading métiers…" : !status.inventory_observed ? "Waiting for inventory" :
            !jobs.some(job => job.level != null) ? "Waiting for Dofus to send métier levels" :
            `${jobs.filter(job => job.level != null).length}/${jobs.length} levels observed`}</span>
          <button type="submit" className="btn metiers-make" disabled={busy || !status?.inventory_observed || !selected.length}>
            {busy ? "Building guide…" : "Make guide"}</button>
        </div>
        {error && <p className="bad small" role="alert">{error}</p>}
      </form>
    </Panel>
    {guide && <Panel title="Guide" right={band && <button className="btn small" onClick={download}>Download</button>}>
      <div className="metiers-plan">
        <div className="metiers-targets">{guide.targets.map(target => <span className="tag" key={target.job_id}>
          {target.name} {target.level} → {target.target_level}
        </span>)}</div>
        {!!guide.inventory_used.length && <details className="metiers-stock">
          <summary>{guide.inventory_used.length} ingredient types credited from inventory</summary>
          <ul>{guide.inventory_used.map(item => <li key={item.item_id}>{item.name} · {formatNumber(item.used)} of {formatNumber(item.in_bag)}</li>)}</ul>
        </details>}
        {!guide.inventory_used.length && <span className="dim small">Inventory checked · no required ingredients in the bag</span>}
        {band ? <>
          <div className="metiers-bar">
            <select aria-label="Level band" value={bandIndex} onChange={event => setBandIndex(Number(event.target.value))}>
              {guide.bands.map((stage, index) => <option key={index} value={index}>{stage.start} → {stage.end}</option>)}
            </select>
            <div className="row gap">
              <button className={`btn small ${view === "guide" ? "active" : ""}`} aria-pressed={view === "guide"} onClick={() => setView("guide")}>Progression</button>
              <button className={`btn small ${view === "bank" ? "active" : ""}`} aria-pressed={view === "bank"} disabled={!band.bank} onClick={() => setView("bank")}>Bank & workshops</button>
            </div>
          </div>
          <GuideSteps key={`${bandIndex}:${view}`} source={(view === "bank" && band.bank) || band.guide} />
        </> : <p>All selected levels are already reached.</p>}
        {guide.preference_source && <a className="dim small" href={guide.preference_source} target="_blank" rel="noreferrer">Ganymède recipe reference</a>}
      </div>
    </Panel>}
  </div>;
}
