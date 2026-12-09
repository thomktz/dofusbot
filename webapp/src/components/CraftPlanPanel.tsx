import { useEffect, useState } from "react";
import { Panel } from "./ui";

type Plan = { state: string; workshops: { skill_id: number; known_maps?: { map_id: number; x?: number | null; y?: number | null; subarea_name?: string | null; confirmed_stations?: number; source?: string }[]; recipes: { objective_id: number; quest: string; name: string; icon_id?: number | null; job_name?: string | null; quantity: number; protocol_observed?: boolean | null; batch_ready?: boolean }[] }[]; requirements: { item_id: number; name: string; icon_id?: number | null; needed: number; have: number; missing: number }[] };

function CraftIcon({ id }: { id?: number | null }) {
  const [failed, setFailed] = useState(false);
  if (id == null || failed) return null;
  return <img className="game-item-icon" src={`/assets/items/${id}.png`} alt="" onError={() => setFailed(true)} />;
}

export function CraftPlanPanel({ revision }: { revision: unknown }) {
  const [plan, setPlan] = useState<Plan | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    fetch("/api/quest-plan", { signal: controller.signal }).then(response => {
      if (!response.ok) throw new Error("Quest plan unavailable");
      return response.json() as Promise<{ craft_queue?: Plan }>;
    }).then(data => setPlan(data.craft_queue ?? null)).catch(() => {});
    return () => controller.abort();
  }, [revision]);
  if (!plan || plan.state !== "planned" || !plan.workshops.length) return null;
  return <Panel title="Crafting preparation" right={<span className="tag dim">{plan.workshops.length} workshops</span>}>
    <div className="craft-plan"><div className="craft-plan-requirements">{plan.requirements.map(item => <div key={item.item_id} className={item.missing ? "missing" : "complete"}><CraftIcon key={item.icon_id ?? "none"} id={item.icon_id} /><strong>{item.name ?? `Item ${item.item_id}`}</strong><span>{item.have} / {item.needed}</span></div>)}</div>
      {plan.workshops.map(workshop => <div className="craft-plan-workshop" key={workshop.skill_id}><small>{workshop.recipes[0]?.job_name?.toLocaleUpperCase() ?? "WORKSHOP"}{workshop.known_maps?.[0] ? ` · ${workshop.known_maps[0].x != null && workshop.known_maps[0].y != null ? `[${workshop.known_maps[0].x}, ${workshop.known_maps[0].y}] ${workshop.known_maps[0].subarea_name ?? ""}` : `map ${workshop.known_maps[0].map_id}`}${workshop.known_maps[0].source ? ` · ${workshop.known_maps[0].source}` : workshop.known_maps[0].confirmed_stations === 0 ? " · unverified" : ""}` : ""}</small>{workshop.recipes.map(recipe => <div key={`${recipe.objective_id}:${recipe.name}`}><span className="atlas-resource-name"><CraftIcon key={recipe.icon_id ?? "none"} id={recipe.icon_id} />{recipe.name} × {recipe.quantity}</span><small>{recipe.quest}{recipe.protocol_observed === false ? " · planned" : recipe.protocol_observed === true ? " · active" : ""}{recipe.batch_ready === true ? " · ingredients allocated" : recipe.batch_ready === false ? " · needs ingredients" : ""}</small></div>)}</div>)}
      <small className="dim">Ingredient totals include planned recipes in the current quest steps.</small>
    </div>
  </Panel>;
}
