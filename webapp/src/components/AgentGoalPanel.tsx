import { useEffect, useRef, useState } from "react";
import type { AgentGoalStatus, QuestProgressStatus } from "../protocol";
import { Panel } from "./ui";
import { GuideRunSteps, guideIdForRun } from "./GuideRunSteps";
import { WorkflowBuilder, type WorkflowBankOptions } from "./WorkflowBuilder";
import { QuestActionTimeline } from "./QuestActionTimeline";

export function AgentGoalPanel({ status, questProgress, mapId, connected, onStart, onStartWorkflow, onSend, onPause, onResume, onReset, onQuestPlan, onChallengeBonus, onFarmingLimits }: {
  status: AgentGoalStatus; questProgress: QuestProgressStatus; mapId?: number | null; connected: boolean;
  onStart: (goal: string, onComplete: "leave_open" | "quit_game") => void; onSend: (text: string) => void; onPause: () => void; onResume: () => void; onReset: () => void; onQuestPlan: () => void;
  onChallengeBonus: (bonus: "auto" | "xp" | "drop") => void;
  onFarmingLimits: (limits: { min_level: number | null; max_level: number | null; min_size: number | null; max_size: number | null; fight_hp_percent: number }) => void;
  onStartWorkflow: (title: string, steps: Record<string, unknown>[], bank: WorkflowBankOptions) => Promise<boolean>;
}) {
  const [text, setText] = useState("");
  const [newGoal, setNewGoal] = useState(false);
  const [showHistory, setShowHistory] = useState(false);
  const [onComplete, setOnComplete] = useState<"leave_open" | "quit_game">("leave_open");
  const [now, setNow] = useState(() => Date.now());
  const [limits, setLimits] = useState({ min_level: "", max_level: "", min_size: "", max_size: "" });
  const [healthLimit, setHealthLimit] = useState("100");
  const transcript = useRef<HTMLDivElement>(null);
  const run = status.run;
  const guideId = guideIdForRun(run);
  const questing = run?.job_kind === "questing" || Boolean(run?.job_spec?.guide_goal);
  const stepProgress = questing && run?.job_spec?.guide_goal ? questProgress.step_progress : null;
  useEffect(() => { transcript.current?.scrollTo({ top: transcript.current.scrollHeight }); }, [run?.messages?.length, run?.state]);
  useEffect(() => {
    if (!run?.job_spec?.ends_at) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [run?.job_spec?.ends_at]);
  const submit = () => { const value = text.trim(); if (!value) return; if (run && !newGoal) onSend(value); else onStart(value, onComplete); setText(""); setNewGoal(false); };
  const activeThinking = Boolean(status.llm_active);
  const activity = activeThinking ? { state: "thinking", detail: "LLM is checking the next step" }
    : status.activity ?? { state: run?.state ?? "idle", detail: run?.state ?? "ready" };
  // This is a conversation, not a packet log. Deterministic quest/farm/fight
  // runner events are represented by their graph/checkmarks and the one-line
  // live activity below; retain only user messages, genuine LLM narration,
  // and messages that need intervention here.
  const conversation = run?.messages?.filter(message => message.role === "user" || message.kind === "llm" || message.kind === "error" || message.kind === "question") ?? [];
  const lastRunningAt = [...(run?.history ?? [])].reverse().find(entry => entry.kind === "state" && entry.state === "running")?.at;
  const currentAlert = run?.error && (run.state === "paused" || run.state === "error") && lastRunningAt != null
    ? [...conversation].reverse().find(message => message.kind === "error" && message.at >= lastRunningAt)
    : undefined;
  const farm = run?.job_spec;
  const pendingLimits = farm?.pending_farming_limits;
  const savedHealthLimit = pendingLimits?.fight_hp_percent ?? farm?.fight_hp_percent ?? 100;
  useEffect(() => { setHealthLimit(String(savedHealthLimit)); }, [run?.goal, savedHealthLimit]);
  useEffect(() => {
    const p = pendingLimits;
    setLimits({ min_level: String((p ? p.min_level : farm?.user_min_total_level) ?? ""),
      max_level: String((p ? p.max_level : farm?.user_max_total_level) ?? ""),
      min_size: String((p ? p.min_size : farm?.user_min_pack_size ?? farm?.min_pack_size) ?? ""),
      max_size: String((p ? p.max_size : farm?.user_max_pack_size ?? farm?.max_pack_size) ?? "") });
  }, [run?.goal, farm?.user_min_total_level, farm?.user_max_total_level, farm?.user_min_pack_size, farm?.user_max_pack_size, farm?.min_pack_size, farm?.max_pack_size, JSON.stringify(pendingLimits)]);
  const parsedLimits = Object.fromEntries(Object.entries(limits).map(([key, value]) => [key, value === "" ? null : Number(value)])) as { min_level: number | null; max_level: number | null; min_size: number | null; max_size: number | null };
  const healthPercent = Number(healthLimit);
  const validLimits = Number.isInteger(healthPercent) && healthPercent >= 1 && healthPercent <= 100 &&
    Object.entries(parsedLimits).every(([key, n]) => n == null || (Number.isInteger(n) && n >= 1 && n <= (key.endsWith("size") ? 8 : 1600))) &&
    (parsedLimits.min_level == null || parsedLimits.max_level == null || parsedLimits.min_level <= parsedLimits.max_level) &&
    (parsedLimits.min_size == null || parsedLimits.max_size == null || parsedLimits.min_size <= parsedLimits.max_size);
  const lastJob = run?.job?.latest_result;
  const resultStats = lastJob?.stats;
  const resultMetrics = [resultStats?.wins != null ? `${resultStats.wins} wins` : null,
    resultStats?.xp_gained != null ? `${resultStats.xp_partial ? "≥ " : ""}${resultStats.xp_gained.toLocaleString()} XP` : null,
    resultStats?.kamas != null ? `${resultStats.kamas.toLocaleString()} kamas` : null].filter(Boolean).join(" · ");
  const subgoal = farm?.quest_subgoal;
  const preparation = farm?.quest_preparation_phase;
  const farmTarget = farm?.target_kind === "monster" ? (farm.monster ?? "Any safe pack") : (farm?.resource ?? "Resources");
  const farmScope = farm?.scope ? `${farm.scope.label ?? farm.scope.requested ?? farm.region ?? "current map"} · ${farm.scope.map_count ?? "?"} maps (${farm.scope.kind ?? "region"})` : (farm?.region ?? "current map only");
  const mapsSeen = Object.keys(farm?.map_memory ?? {}).length;
  const placeholder = !run || newGoal ? "e.g. Complete Incarnam quests" : "Steer it: e.g. don’t fight; talk to the nearest NPC";
  const statusLabel = { runner: "Running", waiting: "Waiting for game", waiting_confirmation: "Waiting for game",
    thinking: "LLM is helping", paused: "Paused", error: "Needs attention", completed: "Complete", idle: "Ready" }[activity.state] ?? activity.state;
  return <Panel title="Agent" className="agent-workbench" right={<span className={`tag agent-live-status ${activeThinking ? "model-active" : ""}`} title={activity.detail}><i className={`agent-state-dot ${activeThinking ? "thinking" : ""}`} />{statusLabel}</span>}>
    {run && <header className="guide-detail-hero agent-goal-hero">
      <div className="agent-goal-title">
        <div className="guide-detail-meta"><span>{questing ? "Questing" : run.job_kind ?? "Goal"}</span></div>
        <h3>{run.goal}</h3>
      </div>
      <div className="agent-controls">
        {status.active ? <button className="btn small" disabled={!connected} onClick={onPause}>Interrupt</button> : run.state !== "completed" &&
          <button className="btn guide-resume small" disabled={!connected} onClick={onResume}>Resume</button>}
        <button className="btn small" onClick={() => { setNewGoal(true); setText(""); }}>New goal</button>
      </div>
      {stepProgress && stepProgress.total > 0 && <div className="guide-progress-box agent-step-progress">
        <strong>{(100 * stepProgress.completed / stepProgress.total).toFixed(1)}%</strong>
        <span>{stepProgress.completed} / {stepProgress.total} quest steps</span>
        <progress value={stepProgress.completed} max={stepProgress.total} aria-label="Goal quest steps completed" />
      </div>}
    </header>}
    {run && questing && <QuestActionTimeline key={`${run.account_id}:${run.goal}`} run={run}
      progress={questProgress} mapId={mapId} detail={activity.detail} />}
    {questing && guideId && <GuideRunSteps guideId={guideId} mapId={mapId}
      revision={`${run?.job_spec?.guide_goal?.current_quest_id ?? ""}:${questProgress.current_action_id ?? ""}`} onOpen={onQuestPlan} />}
    {farm?.bank_trip && <div className="quest-preparation" aria-label="Bank trip">
      <div className="quest-preparation-heading"><strong>Astrub bank</strong><span>{farm.bank_trip.stage}</span></div>
      <div className="quest-preparation-detail">Return to map {farm.bank_trip.origin_map}, cell {farm.bank_trip.origin_cell} · {farm.bank_trip.itinerary.map_hops} planned map hops</div>
      {farm.bank_trip.pending_transfer && <div className="quest-preparation-detail">
        Waiting to confirm {farm.bank_trip.direction} of {farm.bank_trip.pending_transfer.quantity} × {farm.bank_trip.pending_transfer.name ?? farm.bank_trip.pending_transfer.item_id}
      </div>}
      {farm.bank_trip.confirmed.map((item, index) => <div className="quest-preparation-detail" key={index}>
        ✓ {item.name ?? item.item_id} × {item.quantity}
      </div>)}
    </div>}
    {farm?.workflow && <div className="quest-preparation" aria-label="Workflow progress">
      <div className="quest-preparation-heading"><strong>{farm.workflow.title}</strong><span>Step {Math.min(farm.workflow.current_index + 1, farm.workflow.steps.length)} / {farm.workflow.steps.length}</span></div>
      {farm.workflow.steps.map(step => {
        const progress = step.progress;
        const xp = progress?.xp;
        return <div className="quest-preparation-detail" key={step.id}>
          {step.status === "done" ? "✓" : step.status === "doing" ? "▶" : "○"} {step.type === "mixed"
            ? `Farm mobs · ${step.region} · ${step.min_pack_size}+ monsters`
            : step.type === "bank" ? "Bank deposits" : step.type === "withdraw" ? "Bank withdrawals"
            : `${step.type} · item ${step.item_id ?? "list"}`}
          {step.type === "craft" && ` · ${step.crafted ?? 0}/${step.quantity} confirmed`}
          {progress?.pods_percent != null && ` · pods ${progress.pods_percent}%`}
          {progress?.items?.length ? ` · ${progress.items.map(item => `${item.have}/${item.target_quantity}`).join(", ")}` : ""}
          {xp && xp.measured_crafts > 0 && ` · ${xp.observed_xp.toLocaleString()} observed profession XP`}
          {xp && xp.unknown_crafts > 0 && ` · XP unknown for ${xp.unknown_crafts} craft(s)`}
          {progress?.itinerary && ` · ${progress.itinerary.map_hops} planned map hops round trip`}
          {progress?.confirmed?.map((item, index) => <div key={index}>
            ✓ {item.name ?? item.item_id} × {item.quantity}
          </div>)}
        </div>;
      })}
    </div>}
    {farm?.workflow?.steps.some(step => step.type === "mixed") && <div className="quest-preparation" aria-label="Gathering session stats">
      <div className="quest-preparation-heading"><strong>Gathering session</strong>{farm.ends_at && run?.state !== "completed" &&
        <span>{Math.max(0, Math.ceil((farm.ends_at * 1000 - now) / 60_000))} min left</span>}</div>
      <div className="quest-preparation-detail">{farm.stats?.nodes_harvested ?? 0} nodes harvested · {farm.stats?.mobs_killed ?? 0} mobs defeated · {farm.stats?.wins ?? 0} fights won</div>
      {Object.entries(farm.stats?.harvested_resources ?? {}).map(([id, resource]) =>
        <div className="quest-preparation-detail" key={id}>{resource.name} × {resource.quantity} · {resource.nodes} nodes</div>)}
      {Object.entries(farm.stats?.profession_xp ?? {}).map(([id, job]) =>
        <div className="quest-preparation-detail" key={id}>{job.name} · +{job.xp.toLocaleString()} XP</div>)}
    </div>}
    {run && !questing && <div className="quest-preparation" aria-label="Current work">
      <div className="quest-preparation-heading"><strong>Current work</strong><span>{activeThinking ? "LLM …" : activity.state.replace(/_/g, " ")}</span></div>
      {farm?.guide_context?.guide?.title && <div className="quest-preparation-detail">Guide · {farm.guide_context.guide.title}</div>}
      {run.last_narration && <div className="quest-preparation-detail">Last planned step · {run.last_narration}</div>}
      {run.last_action?.action && <div className="quest-preparation-detail">Last action · {run.last_action.action.replace(/_/g, " ")}{run.last_action.args?.map_id != null ? ` · map ${run.last_action.args.map_id}` : ""}</div>}
      <div className="quest-preparation-detail">Now · {activity.detail}</div>
    </div>}
    {run?.job && <div className="progression-insight"><i>◇</i><span>Job · {run.job.kind}{run.job.target ? ` · ${run.job.target}` : ""}{run.job.region ? ` · ${run.job.region}` : ""}{run.job.parent_objective ? ` · for ${run.job.parent_objective}` : ""}</span></div>}
    {lastJob && <div className="progression-insight"><i>{lastJob.outcome === "interrupted" ? "Ⅱ" : "✓"}</i><span>Last job · {lastJob.target ?? lastJob.kind} · {lastJob.reason}{resultMetrics ? ` · ${resultMetrics}` : ""}</span></div>}
    {subgoal && <div className="quest-preparation" aria-label="Quest preparation">
      <div className="quest-preparation-heading"><strong>{farm?.workflow ? "Workflow activity" : "Quest preparation"}</strong><span>{farm?.quest_preparation_active === false ? "Queued" : run?.state === "paused" || run?.state === "error" ? "Paused" : subgoal.target_kind === "monster" ? "Hunting" : "Gathering"}</span></div>
      <div className="quest-preparation-detail">{farm?.quest_preparation_active === false ? "A local quest step is taking priority." : activity.detail}</div>
      <div className="quest-preparation-items">
        {subgoal.source === "workflow mixed" ? <div><span>{subgoal.resource_names?.length === 0 ? "Mobs only" : subgoal.prefer_fights ? "Fights first" : "Gathering first"}</span>{subgoal.resource_names?.length !== 0 && <small>{subgoal.resource_names?.join(", ") ?? "All resources"}</small>}</div> : subgoal.requirements?.length ? subgoal.requirements.map(item => <div key={item.item_id} className={item.missing === 0 ? "complete" : ""} title={item.recipes?.length ? `For ${item.recipes.join(", ")}` : undefined}><span>{item.resource}</span><b>{item.have} / {item.target_quantity}</b>{item.missing > 0 && !subgoal.gatherable_item_ids?.includes(item.item_id) && <small>Other source needed</small>}</div>) : <div><span>{subgoal.resource}</span><b>{subgoal.have ?? "?"} / {subgoal.target_quantity}</b></div>}
      </div>
      <small>{subgoal.region ?? "Current map"} · {subgoal.source === "workflow mixed" ? "Mixed farming" : subgoal.target_kind === "monster" ? `Hunting ${subgoal.monster || "potential sources"} for a drop` : "Gathering resources"}</small>
      {subgoal.target_kind === "monster" && subgoal.potential_drop_monster_ids && <small>{subgoal.potential_drop_monster_ids.length ? `${subgoal.potential_drop_monster_ids.length} potential monster sources · drop conditions unverified` : "No monster source found in installed data"}</small>}
    </div>}
    {preparation && <div className="quest-preparation" aria-label="AI quest preparation">
      <div className="quest-preparation-heading"><strong>{preparation.quest ?? "Quest preparation"}</strong><span>{activeThinking ? "AI thinking" : run?.state === "paused" || run?.state === "error" ? "Paused" : "AI-guided"}</span></div>
      <div className="quest-preparation-detail">{preparation.recipe?.name ?? preparation.objective ?? "Preparing the recipe"} · {activity.detail}</div>
      <div className="quest-preparation-items">{preparation.requirements?.map(item => <div key={item.item_id} className={item.missing === 0 ? "complete" : ""}><span>{item.resource}</span><b>{item.have} / {item.target_quantity}</b></div>)}</div>
    </div>}
      {run?.job_kind === "farming" && <div className="agent-farm-plan progression-card" aria-label="Farming plan">
        <div className="progression-heading"><strong>{farm?.target_level ? `Level ${farm.progression?.current_level ?? "?"} → ${farm.target_level}` : "Farming"}</strong><small>{run.state.replace(/_/g, " ")}</small></div>
        <div className="progression-metrics">
          <div title="Target"><i>⚔</i><span>{farmTarget}</span></div>
          {farm?.target_kind === "monster" && <div title="The bot attempts to select this reward during fight placement"><i>✦</i><label>Challenge reward <select aria-label="Challenge reward preference" disabled={!connected || !status.challenge_bonus_preference_available} value={farm.challenge_bonus ?? "auto"} onChange={e => onChallengeBonus(e.target.value as "auto" | "xp" | "drop")}><option value="auto">Auto</option><option value="xp">XP</option><option value="drop">Drop</option></select> <small>{status.challenge_bonus_preference_available ? "at placement" : "reload backend"}</small></label></div>}
          <div title="Region"><i>◇</i><span>{farmScope}</span></div>
          {farm?.target_kind === "monster" && <div title="Pack size"><i>◈</i><span>{farm.min_pack_size ?? 3}{farm.max_pack_size != null ? `–${farm.max_pack_size}` : "+"} per pack</span></div>}
          {farm?.user_max_total_level != null ? <div title="Combined monster-group level"><i>⬡</i><span>Group level {farm.user_min_total_level != null ? `${farm.user_min_total_level}–` : "≤ "}{farm.user_max_total_level + Math.max(0, (farm.progression?.current_level ?? farm.user_total_level_baseline ?? 0) - (farm.user_total_level_baseline ?? farm.progression?.current_level ?? 0))}</span></div> : farm?.progression?.current_level && farm.progression.max_level_ratio ? <div title="Maximum combined monster level"><i>⬡</i><span>Group level ≤ {Math.max(1, Math.floor(farm.progression.current_level * farm.progression.max_level_ratio))}</span></div> : null}
          <div title="Maps observed"><i>⌖</i><span>{mapsSeen} maps</span></div>
          {farm?.ends_at && <div title="Time remaining"><i>◷</i><span>{Math.max(0, Math.ceil((farm.ends_at * 1000 - now) / 60_000))} min</span></div>}
          {(farm?.stats?.fight_xp_records ?? 0) > 0 && <div title="XP from confirmed fight results"><i>✧</i><span>{farm!.stats!.fight_xp!.toLocaleString()} XP · {farm!.stats!.fight_xp_records} fights</span></div>}
          {farm?.stats?.fight_interval_average_seconds != null && <div title="From the previous fight result to the next attack being queued; includes travel and healing"><i>⏱</i><span>{Math.round(farm.stats.fight_interval_average_seconds)}s between fights · {farm.stats.fight_intervals_count} gaps</span></div>}
          {farm?.stats?.kamas != null && <div title="Kamas awarded directly by fights"><i>◆</i><span>{farm.stats.kamas.toLocaleString()} kamas{farm.stats.direct_kamas_per_hour != null ? ` · ${farm.stats.direct_kamas_per_hour.toLocaleString()}/h` : ""}</span></div>}
          {farm?.stats?.resource_value != null && <div title="Estimated resource value at observed market prices; excludes equipment and unpriced drops"><i>◈</i><span>~{farm.stats.resource_value.toLocaleString()} kamas in resources{farm.stats.resource_value_per_hour != null ? ` · ~${farm.stats.resource_value_per_hour.toLocaleString()}/h` : ""}</span></div>}
          {((farm?.stats?.resource_unpriced ?? 0) + (farm?.stats?.resource_unknown_category ?? 0)) > 0 && <div title="Not included in the value estimate"><i>?</i><span>{farm?.stats?.resource_unpriced ?? 0} unpriced resources · {farm?.stats?.resource_unknown_category ?? 0} unclassified drops</span></div>}
        </div>
        {farm?.target_kind === "monster" && <div className="farm-limits" aria-label="Edit farming limits">
          <strong>Farming limits</strong><div className="farm-limit-fields">{([ ["min_level", "Min group level"], ["max_level", "Max group level"], ["min_size", "Min monsters"], ["max_size", "Max monsters"] ] as const).map(([key, label]) => <label key={key}>{label}<input type="number" min="1" max={key.endsWith("size") ? 8 : 1600} value={limits[key]} placeholder="Any" onChange={e => setLimits(old => ({ ...old, [key]: e.target.value }))} /></label>)}
            <label>Fight health threshold (%)<input type="number" min="1" max="100" step="1" value={healthLimit} onChange={e => setHealthLimit(e.target.value)} /></label>
          </div>
          <div className="farm-limit-footer"><button disabled={!connected || !validLimits} onClick={() => onFarmingLimits({ ...parsedLimits, fight_hp_percent: healthPercent })}>Save limits</button><small>{pendingLimits ? "Saved · applies when out of combat" : "Applies now, or after the current fight"}</small></div>
        </div>}
        {farm?.progression && <div className="progression-insight"><i>◈</i><span>{farm.progression.observations_total ?? farm.progression.observations?.length ?? 0} fights assessed · {farm.progression.reason}</span></div>}
        {farm?.progression?.model_review && <div className="progression-insight"><i>✦</i><div><span>{farm.progression.model_review.target_map_id != null ? `Suggested map ${farm.progression.model_review.target_map_id} · historical sighting · ` : ""}{farm.progression.model_review.reason}</span>{farm.progression.model_review.next_steps.map((step, index) => <div className="progression-step" key={index}>→ {step}</div>)}</div></div>}
        {farm?.progression?.equipment_recommendations?.map(item => <div className="progression-insight" key={item.uid}><i>◆</i><span>{item.name ?? "Equipment"} · {item.reason}</span></div>)}
        {farm?.progression?.review_error && <div className="progression-insight bad">Model review unavailable · {farm.progression.review_error}</div>}
      </div>}
    {(conversation.length > 0 || activeThinking) && <section className="agent-assistance" aria-label="Conversation">
      <header><h3>Conversation</h3>{conversation.length > 3 && <button className="btn small" type="button" aria-expanded={showHistory}
        onClick={() => setShowHistory(value => !value)}>{showHistory ? "Show recent" : "Show history"}</button>}</header>
      <div className="agent-chat" ref={transcript} aria-live="polite">
        {(showHistory ? conversation : conversation.slice(-3)).map((message, index) => <div className={`agent-message ${message.role} ${message.kind ?? ""} ${message.kind === "error" && message !== currentAlert ? "historical" : ""}`} key={`${message.at}-${index}`}><span>{message.role === "user" ? "You" : message.kind === "llm" ? "LLM" : message.kind === "error" && message !== currentAlert ? "Earlier alert" : "Attention"} · {new Date(message.at * 1000).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" })}</span><p>{message.text}</p></div>)}
        {activeThinking && <div className="agent-typing" aria-label="LLM is checking the next step"><span>LLM</span><i /><i /><i /></div>}
      </div>
    </section>}
    <form className="goal-form agent-composer" onSubmit={event => { event.preventDefault(); submit(); }}>
      <input value={text} onChange={event => setText(event.target.value)} disabled={!connected}
        placeholder={placeholder} />
      <button disabled={!connected || !text.trim()}>{run && !newGoal ? "Send" : "Start"}</button>
    </form>
    {(!run || newGoal) && <label className="small">After timed farming finishes: <select value={onComplete} onChange={event => setOnComplete(event.target.value as "leave_open" | "quit_game")}><option value="leave_open">Leave game open</option><option value="quit_game">Quit this profile's game</option></select></label>}
    {run?.error && !currentAlert && <div className="bad small" role="status">{run.error}</div>}
    <details className="agent-options">
      <summary>Goal options</summary>
      <WorkflowBuilder connected={connected} onStart={onStartWorkflow} />
      <div className="agent-controls">
        {!guideId && <button className="btn small" disabled={!connected} onClick={onQuestPlan}>Quest guides</button>}
        {run && <button className="btn small danger" disabled={!connected} onClick={onReset}>Clear chat & goal</button>}
      </div>
    </details>
  </Panel>;
}
