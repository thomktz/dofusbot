import { useEffect, useRef, useState } from "react";
import type { AgentGoalStatus, QuestProgressStatus } from "../protocol";

type QuestRun = NonNullable<AgentGoalStatus["run"]>;

export function QuestActionTimeline({ run, progress, mapId, detail }: {
  run: QuestRun; progress: QuestProgressStatus; mapId?: number | null; detail: string;
}) {
  const actions = progress.goal && progress.goal !== run.goal ? [] : progress.actions;
  const finished = run.state === "completed";
  const paused = run.state === "paused" || run.state === "error";
  const focus = finished ? undefined : run.job_spec?.quest_objective_focus;
  const focusedAction = actions.find(action => focus && action.status !== "done" && action.element_id == null &&
    action.quest_id === focus.quest_id && action.objective_id === focus.objective_id);
  const next = actions.find(action => action.id === progress.current_action_id && action.status !== "done");
  const remaining = actions.filter(action => action.status !== "done" && !action.deferred_reason && action.id !== focusedAction?.id);
  const questOrder = new Map(progress.quests.flatMap(quest => quest.nodes).map((node, index) => [node.id, index]));
  const queue = focus ? remaining.filter(action => action.quest_id === focus.quest_id).sort((a, b) =>
    (questOrder.get(a.id) ?? Number.MAX_SAFE_INTEGER) - (questOrder.get(b.id) ?? Number.MAX_SAFE_INTEGER))
    : next ? [next, ...remaining.filter(action => action.id !== next.id)] : remaining;

  const pending = run.current_quest_action;
  const travelling = pending?.startsWith("Go to ") === true;
  const goalLabel = focusedAction?.label ?? (focus?.label ? [focus.quest, focus.label].filter(Boolean).join(" · ") : null);
  const planned: { label: string; key: string; location?: string }[] = [];
  let atMap = travelling ? run.last_action?.args?.map_id ?? mapId : mapId;
  const subgoal = run.job_spec?.quest_subgoal;
  for (const item of run.job_spec?.guide_delivery_preparation?.requirements ?? []) {
    if (item.missing <= 0) continue;
    const destination = item.purchase ? ` at [${item.purchase.coords.join(", ")}]` : "";
    planned.push({ label: `${item.purchase ? "Buy" : "Obtain"} ${item.missing} × ${item.resource}${destination}`, key: `delivery-${item.item_id}` });
  }
  const requirements = subgoal?.requirements ?? run.job_spec?.quest_preparation_phase?.requirements;
  for (const item of requirements ?? []) {
    if (item.missing > 0) planned.push({ label: `${subgoal?.target_kind === "monster" ? "Obtain" : "Gather"} ${item.missing} × ${item.resource}`, key: `resource-${item.item_id}` });
  }
  for (const action of queue) {
    if (!focus && planned.length >= 5) break;
    let location: string | undefined;
    if (action.map_id && action.map_id !== atMap) {
      const coords = progress.timeline_coordinates?.[action.map_id];
      location = coords ? `At [${coords.join(", ")}]` : `Map ${action.map_id}`;
      atMap = action.map_id;
    }
    if (planned[planned.length - 1]?.label !== action.label) planned.push({ label: action.label, key: action.id, location });
  }
  const future = finished ? [] : planned.filter(step => step.label !== pending);
  const upcoming = future.slice(0, 4);
  const later = focus ? future.slice(4) : [];
  const recent = run.confirmed_quest_actions?.slice(-4) ?? [];
  const sourcing = run.job_spec?.guide_delivery_preparation?.requirements.filter(item => item.missing > 0 && item.sources?.length) ?? [];
  const guideQuest = run.job_spec?.guide_goal?.current_quest_name;
  const currentLabel = goalLabel || (!finished && guideQuest) || (travelling && run.last_narration) || pending ||
    (finished ? "Quest goal complete" : paused ? "Quest paused" : "Choosing next action");
  const currentStatus = finished ? "Complete" : paused ? "Paused" : pending || focus ? "Now" : "Planning";
  const step = !paused && pending && pending !== currentLabel ? pending : null;
  const confirmation = travelling && /^waiting for Dofus to confirm navigate to map$/i.test(detail)
    ? "Waiting for map arrival" : detail;
  const viewport = useRef<HTMLDivElement>(null);
  const currentRow = useRef<HTMLLIElement>(null);
  const [following, setFollowing] = useState(true);

  useEffect(() => {
    if (!following || !viewport.current || !currentRow.current) return;
    const scroll = viewport.current;
    const row = currentRow.current.getBoundingClientRect();
    const bounds = scroll.getBoundingClientRect();
    scroll.scrollTop += row.top - bounds.top - Math.min(48, scroll.clientHeight / 4);
  }, [following, currentLabel, step, recent[0]?.at]);

  return <section className="quest-timeline" aria-label="Quest actions">
    <header className="quest-timeline-heading">
      <h3>Quest actions</h3>
      <button className="btn small" type="button" aria-pressed={following} onClick={() => setFollowing(value => !value)}>
        {following ? "Following live" : "Follow live"}
      </button>
    </header>
    <div className="quest-timeline-scroll" ref={viewport} tabIndex={0} role="region" aria-label="Scroll quest actions">
    <ol className="guide-route">
      {recent.map((step, index) => <li className="quest-timeline-step done guide-stop confirmed" key={`${step.at}-${index}`}>
        <span className="quest-timeline-icon guide-stop-marker" aria-hidden="true">✓</span>
        <article className="quest-timeline-card"><strong>{step.label}</strong><small>Confirmed</small></article>
      </li>)}
      <li className={`quest-timeline-step current guide-stop${paused || finished ? " stopped" : ""}`}
        aria-current="step" ref={currentRow}>
        <span className="quest-timeline-icon guide-stop-marker" aria-hidden="true">{finished ? "✓" : paused ? "Ⅱ" : "◆"}</span>
        <article className="quest-timeline-card" aria-live="polite">
          <div><strong>{currentLabel}</strong>{step && <span className="quest-timeline-detail">{step}</span>}
            {!finished && confirmation && confirmation !== "Runner" && confirmation.toLowerCase() !== currentStatus.toLowerCase() &&
              <span className="quest-timeline-detail">{confirmation}</span>}</div>
          <small>{currentStatus}</small>
        </article>
      </li>
      {upcoming.map(step => <li className="quest-timeline-step next guide-stop" key={step.key}>
        <span className="quest-timeline-icon guide-stop-marker" aria-hidden="true">›</span>
        <article className="quest-timeline-card">
          <div><strong>{step.label}</strong>{step.location && <span className="quest-timeline-detail">{step.location}</span>}</div><small>Next</small>
        </article>
      </li>)}
    </ol>
    {later.length > 0 && <details className="quest-timeline-more" open>
      <summary>{later.length} more in this quest</summary>
      <ol className="guide-route">{later.map(step => <li className="quest-timeline-step next guide-stop" key={step.key}>
        <span className="quest-timeline-icon guide-stop-marker" aria-hidden="true">›</span>
        <article className="quest-timeline-card">
          <div><strong>{step.label}</strong>{step.location && <span className="quest-timeline-detail">{step.location}</span>}</div>
        </article>
      </li>)}</ol>
    </details>}
    </div>
    {sourcing.length > 0 && <details className="quest-timeline-sources">
      <summary>Acquisition options</summary>
      {sourcing.map(item => <section key={item.item_id}>
        <h4>{item.missing} × {item.resource}</h4>
        <ul>{item.sources?.map(source => {
          const current = source.kind === item.selected_source;
          const details = [source.coords && `[${source.coords.join(", ")}]`,
            source.professions?.map(job => `${job.name ?? "Profession"} lv. ${job.min_level}`).join(", "),
            source.recipe && `${source.recipe.job_name ?? "Profession"} lv. ${source.recipe.level}`,
            source.recipe?.ingredients?.map(ingredient => `${ingredient.quantity} × ${ingredient.name ?? "ingredient"}`).join(", "),
            source.monsters?.map(monster => monster.name).filter(Boolean).join(", "),
            source.subareas?.map(area => area.subarea_name).filter(Boolean).join(", "),
            source.offers?.map(offer => {
              const locations = offer.observed_locations?.map(map =>
                map.x != null && map.y != null ? `[${map.x}, ${map.y}]` : `map ${map.map_id}`).join(", ");
              return `${offer.npc} (${offer.price} kamas${locations ? `, ${locations}` : ", location unverified"})`;
            }).join(", "),
            source.failed ?? source.evidence].filter(Boolean).join(" · ");
          return <li key={source.kind} className={current ? "selected" : ""}>
            <strong>{source.label}</strong><small>{source.failed ? "Tried" : current ? "Trying" : source.priority === "last_resort" ? "Last resort" : "Alternative"}</small>
            {details && <span>{details}</span>}
          </li>;
        })}</ul>
      </section>)}
    </details>}
  </section>;
}
