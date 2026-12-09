import { useEffect, useState } from "react";
import type { AgentGoalStatus } from "../protocol";

/** A persistent, compact view of the active character's current objective. */
export function MissionBar({ status, onOpen, onPause, onResume }: {
  status: AgentGoalStatus; onOpen: () => void; onPause: () => void; onResume: () => void;
}) {
  const [now, setNow] = useState(() => Date.now());
  const run = status.run;
  useEffect(() => {
    if (!run?.job_spec?.ends_at || !status.active) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [run?.job_spec?.ends_at, status.active]);
  if (!run) return null;
  const activity = status.activity;
  const state = status.llm_active ? "thinking" : activity?.state ?? run.state;
  const detail = activity?.detail ?? run.error ?? run.state.replace(/_/g, " ");
  const stats = run.job_spec?.stats;
  const remaining = run.job_spec?.ends_at && status.active
    ? Math.max(0, Math.ceil((run.job_spec.ends_at * 1000 - now) / 60000)) : null;
  return <section className={`mission-bar ${state}`} aria-label="Current goal">
    <button className="mission-main" onClick={onOpen} title="Open agent workspace">
      <span className="mission-icon" aria-hidden="true">✦</span>
      <span className="mission-copy"><span className="mission-label">Current goal <i /> {status.llm_active ? "LLM …" : state.replace(/_/g, " ")}</span>
        <strong>{run.goal}</strong>{!status.llm_active && <small>{detail}</small>}</span>
    </button>
    <div className="mission-facts">
      {stats?.wins != null && <span title="Confirmed fight wins">⚔ <b>{stats.wins}</b></span>}
      {stats?.fight_xp_records ? <span title={`XP from ${stats.fight_xp_records} confirmed fight results`}>✧ <b>{(stats.fight_xp ?? 0).toLocaleString()}</b></span> : null}
      {stats?.kamas != null && <span title="Kamas from recorded fights">◉ <b>{stats.kamas.toLocaleString()}</b></span>}
      {stats?.inventory_observed && Object.values(stats.resource_gains ?? {}).slice(0, 2).map(item => <span key={item.name} title="Gathered this session">♧ <b>{item.quantity.toLocaleString()} {item.name}</b></span>)}
      {remaining != null && <span title="Time remaining">◷ <b>{remaining}m</b></span>}
    </div>
    {status.active ? <button className="mission-action" onClick={onPause}>Pause</button>
      : run.state !== "completed" && <button className="mission-action" onClick={onResume}>Resume</button>}
  </section>;
}
