import { useState } from "react";
import type { NetworkJob, ProfessionPlan, ProfessionPlanRequest } from "../protocol";
import { Panel } from "./ui";

const evidence: Record<string, string> = {
  live: "currently observed",
  historical_atlas: "historical sighting",
  inferred_atlas: "inferred atlas location",
  region_only: "region known, node location unknown",
  historical_workshop: "observed workshop",
  installed_workshop: "installed workshop reference",
  bank_observation: "previous bank observation",
  pods_projection: "estimated carry limit",
};

function description(step: NonNullable<ProfessionPlan["batch"]>["steps"][number]) {
  if (step.type === "craft") return `Craft ${step.quantity} × ${step.name ?? step.item_id}`;
  const targets = step.items?.map(item => `${item.quantity} × ${item.name ?? item.item_id}`).join(", ");
  return step.type === "bank" ? `Deposit ${targets || "surplus resources"}` :
    step.type === "withdraw" ? `Withdraw until the bag holds ${targets}` : `Gather until the bag holds ${targets}`;
}

export function ProfessionPlanner({ jobs, region, connected, canStart, active, currentStep, onStart }: {
  jobs: NetworkJob[]; region?: string | null; connected: boolean; canStart: boolean;
  active?: { revision: number; plan?: ProfessionPlan | null }; currentStep?: number;
  onStart: (request: ProfessionPlanRequest) => Promise<boolean>;
}) {
  const [editing, setEditing] = useState(false);
  const [draftRegion, setDraftRegion] = useState(region ?? "");
  const [levels, setLevels] = useState<Record<number, string>>({});
  const [pods, setPods] = useState("90");
  const [preview, setPreview] = useState<{ request: ProfessionPlanRequest; plan: ProfessionPlan }>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const available = jobs.filter(job => job.job_id != null).sort((a, b) => (a.name ?? "").localeCompare(b.name ?? ""));
  const plan = editing ? preview?.plan : active?.plan;
  const invalidate = () => { setPreview(undefined); setError(""); };
  const inspect = async () => {
    const targets = Object.entries(levels).filter(([, value]) => value.trim()).map(([job_id, level]) => ({ job_id: Number(job_id), level: Number(level) }));
    const bank_at_pods = pods.trim() ? Number(pods) : null;
    if (!draftRegion.trim() || !targets.length || targets.some(({ level }) => !Number.isInteger(level) || level < 1 || level > 200)
        || (bank_at_pods != null && (!Number.isInteger(bank_at_pods) || bank_at_pods < 1 || bank_at_pods > 100))) {
      setError("Enter a region, at least one target level from 1 to 200, and a pods threshold from 1 to 100 or blank.");
      return;
    }
    const request = { targets, region: draftRegion.trim(), bank_at_pods };
    setBusy(true);
    setError("");
    try {
      const response = await fetch("/api/agent/professions/plan", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Profession plan unavailable.");
      setPreview({ request, plan: data as ProfessionPlan });
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Profession plan unavailable.");
    } finally { setBusy(false); }
  };
  return <Panel title="Profession progression" right={<button className="btn small" onClick={() => {
    if (!editing && !draftRegion && region) setDraftRegion(region);
    setEditing(!editing);
  }}>{editing ? "Close planner" : "Plan target levels"}</button>}>
    {editing && <div className="quest-preparation">
      <label className="small">Gathering region <input value={draftRegion} disabled={busy} onChange={event => { setDraftRegion(event.target.value); invalidate(); }} /></label>
      <label className="small">Bank at pods % <input type="number" min="1" max="100" placeholder="Off" value={pods} disabled={busy} onChange={event => { setPods(event.target.value); invalidate(); }} /></label>
      <div className="quest-preparation-items">{available.map(job => {
        const id = job.job_id!;
        return <label className="small" key={id}>{job.name ?? `Profession ${id}`} · level {job.level ?? "unknown"}
          <input type="number" min="1" max="200" value={levels[id] ?? ""} placeholder="Target" disabled={busy}
            onChange={event => { setLevels(previous => ({ ...previous, [id]: event.target.value })); invalidate(); }} />
        </label>;
      })}</div>
      {!available.length && <small>Waiting for profession levels from the game.</small>}
      <div className="agent-controls">
        <button className="btn small" disabled={!connected || busy || !available.length} onClick={() => void inspect()}>Preview next batch</button>
        <button className="btn small" disabled={!canStart || busy || preview?.plan.state !== "planned"} onClick={async () => {
          if (!preview) return;
          setBusy(true);
          try { if (await onStart(preview.request)) setEditing(false); }
          finally { setBusy(false); }
        }}>Start progression</button>
      </div>
      {error && <div className="bad small">{error}</div>}
    </div>}
    {plan && <div className="quest-preparation" aria-label="Profession plan">
      <div className="quest-preparation-heading"><strong>{plan.region}</strong><span>{editing ? "Preview" : `Plan ${active?.revision}`}</span></div>
      {plan.targets.map(target => {
        const live = editing ? undefined : jobs.find(job => job.job_id === target.job_id);
        const level = live?.level ?? target.level;
        const remaining = live?.xp != null && live?.xp_next != null
          ? Math.max(0, live.xp_next - live.xp) : target.xp_to_next;
        const reached = level != null ? level >= target.target_level : target.state === "complete";
        return <div className="quest-preparation-detail" key={target.job_id}>
          {target.name} · level {level ?? "unknown"} → {target.target_level}
          {reached ? " · reached" : remaining != null ? ` · ${remaining} XP to next level` : ""}
        </div>;
      })}
      {plan.reason && <small>{plan.reason}</small>}
      {plan.batch && <>
        <div className="quest-preparation-detail"><strong>{plan.batch.name} × {plan.batch.quantity}</strong>
          {plan.batch.xp == null ? " · XP unknown, one measurement attempt" : ` · ~${Math.round(plan.batch.xp)} XP from ${plan.batch.xp_estimate.samples} observed samples`}
          { ` · ~${plan.batch.seconds}s · ${plan.batch.map_hops} map hops`}
          {plan.batch.peak_pods != null ? ` · ~${plan.batch.peak_pods} peak pods` : " · peak pods unknown"}
        </div>
        {plan.batch.kind === "gather" && plan.batch.xp_estimate.xp_per_action != null &&
          <div className="quest-preparation-detail">Observed average per harvest · {plan.batch.xp_estimate.xp_per_action.toFixed(1)} XP
            {plan.batch.xp_estimate.units_per_action != null && ` · ${plan.batch.xp_estimate.units_per_action.toFixed(1)} items`}
          </div>}
        {plan.batch.ingredients.map(item => <div className="quest-preparation-detail" key={item.item_id}>
          {item.name} · {item.quantity} required · {item.bag} in bag{item.bank ? ` · ${item.bank} planned from bank` : ""}
        </div>)}
        <ol>{plan.batch.steps.map((step, index) => <li key={index}>
          {!editing && currentStep === index ? "Current · " : ""}{description(step)}
          {step.location.map_id != null ? ` · map ${step.location.map_id}` : ""}
          { ` · ${evidence[step.location.evidence] ?? step.location.evidence}`}
        </li>)}</ol>
        <small>Replans after a batch and when observed levels change. Later unlocks and XP are evaluated as they appear.</small>
      </>}
    </div>}
  </Panel>;
}
