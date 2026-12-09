import { useEffect, useState } from "react";

type Kind = "mixed" | "gather" | "hunt" | "craft" | "bank";
type Draft = { type: Kind; region: string; items: string; item: string; quantity: string; minPack: string; pods: string; bankScope: "resources" | "selected"; resourceMode: "none" | "selected" | "all"; resourceIds: number[] };
type Resource = { id: number; name: string; icon_id: number | null };
const fresh = (type: Kind): Draft => ({ type, region: type === "craft" ? "" : "Incarnam", items: "", item: "", quantity: "1", minPack: "3", pods: "100", bankScope: "resources", resourceMode: "none", resourceIds: [] });

export type WorkflowBankOptions = { bank_at_pods: number | null; use_bank_for_crafts: boolean; duration_minutes?: number };

async function loadResources(region: string, signal?: AbortSignal): Promise<Resource[]> {
  const response = await fetch(`/api/agent/workflow/resources?region=${encodeURIComponent(region)}`, { signal });
  if (response.status === 404) throw new Error("Restart the backend to load the farming options.");
  if (response.status === 422) throw new Error(`Region not found: ${region || "enter a region"}.`);
  if (!response.ok) throw new Error("Could not load gatherable resources.");
  return (await response.json()).resources;
}

function ResourcePicker({ region, selected, onChange }: { region: string; selected: number[]; onChange: (ids: number[]) => void }) {
  const [resources, setResources] = useState<Resource[] | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    if (!region) return;
    const request = new AbortController();
    const timer = window.setTimeout(async () => {
      try {
        const items = await loadResources(region, request.signal);
        if (!request.signal.aborted) setResources(items);
      } catch (failure) {
        if (!request.signal.aborted) setError(failure instanceof Error ? failure.message : "Could not load resources.");
      }
    }, 200);
    return () => { window.clearTimeout(timer); request.abort(); };
  }, [region]);
  if (!region || error || !resources?.length) {
    return <p className={error ? "bad small" : "dim small"}>{error || (!region ? "Enter a region." : resources ? "No gatherable resources listed." : "Loading resources…")}</p>;
  }
  return <div className="workflow-resources" role="group" aria-label="Resources to gather">
    {resources.map(item => <label key={item.id}>
      <input type="checkbox" checked={selected.includes(item.id)} onChange={event => onChange(
        event.target.checked ? [...selected, item.id] : selected.filter(id => id !== item.id),
      )} />
      {item.icon_id != null && <img className="game-item-icon" src={`/assets/items/${item.icon_id}.png`} alt="" loading="lazy"
        onError={event => { event.currentTarget.hidden = true; }} />}
      {item.name}
    </label>)}
  </div>;
}

export function WorkflowBuilder({ connected, onStart }: { connected: boolean; onStart: (title: string, steps: Record<string, unknown>[], bank: WorkflowBankOptions) => Promise<boolean> }) {
  const [open, setOpen] = useState(false);
  const [title, setTitle] = useState("Incarnam gathering and fights");
  const [steps, setSteps] = useState<Draft[]>([fresh("mixed"), fresh("bank")]);
  const [bankPods, setBankPods] = useState("");
  const [minutes, setMinutes] = useState("");
  const [bankForCrafts, setBankForCrafts] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const change = (index: number, patch: Partial<Draft>) => setSteps(old => old.map((step, i) => i === index ? { ...step, ...patch } : step));
  const move = (index: number, delta: number) => setSteps(old => { const next = [...old]; const dest = index + delta; if (dest < 0 || dest >= next.length) return old; [next[index], next[dest]] = [next[dest], next[index]]; return next; });
  const start = async () => {
    try {
      if (!title.trim() || !steps.length) throw new Error("Add a title and at least one step.");
      const positive = (text: string) => { const n = Number(text); if (!Number.isInteger(n) || n < 1) throw new Error("Quantities must be positive whole numbers."); return n; };
      const bankAt = bankPods.trim() ? positive(bankPods) : null;
      if (bankAt != null && bankAt > 100) throw new Error("The bank threshold must be at most 100%.");
      const duration = minutes.trim() ? positive(minutes) : undefined;
      if (duration != null && duration > 1440) throw new Error("The duration must be at most 1440 minutes.");
      const itemList = (text: string) => {
        const items = text.split("\n").filter(line => line.trim()).map(line => {
          const match = line.match(/^(.+?)\s*:\s*(\d+)\s*$/);
          if (!match) throw new Error("Use one item per line, like Blé: 100.");
          return { item_id: match[1].trim(), quantity: positive(match[2]) };
        });
        if (!items.length) throw new Error("Enter at least one item.");
        return items;
      };
      const plan: Record<string, unknown>[] = steps.map(step => {
        if (step.type === "mixed") {
          if (step.resourceMode === "selected" && !step.resourceIds.length) throw new Error("Choose resources or select Mobs only.");
          return { type: step.type, region: step.region.trim(), min_pack_size: positive(step.minPack),
            pods_percent: positive(step.pods), prefer_fights: true,
            ...(step.resourceMode === "all" ? {} : { resource_ids: step.resourceMode === "none" ? [] : step.resourceIds }) };
        }
        if (step.type === "bank") return step.bankScope === "resources"
          ? { type: "bank", all_resources: true } : { type: "bank", items: itemList(step.items) };
        if (step.type === "gather") return { type: "gather", region: step.region.trim(), items: itemList(step.items) };
        if (!step.item.trim()) throw new Error("Enter an item name or ID.");
        return { type: step.type, item_id: step.item.trim(), quantity: positive(step.quantity), ...(step.region.trim() ? { region: step.region.trim() } : {}) };
      });
      setError(""); setBusy(true);
      const regions = new Set(steps.filter(step => step.type === "mixed").map(step => step.region.trim()));
      await Promise.all([...regions].map(region => loadResources(region)));
      if (await onStart(title.trim(), plan, { bank_at_pods: bankAt, use_bank_for_crafts: bankForCrafts, duration_minutes: duration })) setOpen(false);
      else setError("Could not start workflow; see the error notification.");
    } catch (e) { setError(e instanceof Error ? e.message : "Invalid workflow."); }
    finally { setBusy(false); }
  };
  return <div className="workflow-builder">
    <button className="btn small" onClick={() => setOpen(!open)}>{open ? "Close workflow builder" : "Create workflow"}</button>
    {open && <div className="quest-preparation" aria-label="Workflow builder">
      <label className="small">Name <input value={title} onChange={e => setTitle(e.target.value)} /></label>
      <label className="small">Duration (minutes) <input type="number" min="1" max="1440" placeholder="Unlimited" value={minutes} onChange={e => setMinutes(e.target.value)} /></label>
      <label className="small">Deposit surplus resources at pods % <input type="number" min="1" max="100" placeholder="Off" value={bankPods} onChange={e => setBankPods(e.target.value)} /></label>
      <label className="small"><input type="checkbox" checked={bankForCrafts} onChange={e => setBankForCrafts(e.target.checked)} /> Check the bank for missing craft ingredients</label>
      {steps.map((step, index) => <div className="workflow-step" key={index}>
        <div className="quest-preparation-heading"><strong>Step {index + 1}</strong><span><button className="btn small" onClick={() => move(index, -1)} disabled={index === 0}>↑</button> <button className="btn small" onClick={() => move(index, 1)} disabled={index === steps.length - 1}>↓</button> <button className="btn small" onClick={() => setSteps(old => old.filter((_, i) => i !== index))}>×</button></span></div>
        <select value={step.type} onChange={e => change(index, { ...fresh(e.target.value as Kind) })}><option value="mixed">Farm mobs + optional gathering</option><option value="gather">Gather resources</option><option value="hunt">Hunt for drops</option><option value="craft">Craft</option><option value="bank">Deposit items in bank</option></select>
        {(["mixed", "gather", "hunt"] as Kind[]).includes(step.type) && <label className="small">Region <input value={step.region} onChange={e => change(index, { region: e.target.value, resourceIds: [] })} /></label>}
        {step.type === "mixed" && <>
          <label className="small">Minimum monsters <input type="number" min="1" max="8" value={step.minPack} onChange={e => change(index, { minPack: e.target.value })} /></label>
          <label className="small">Stop at pods % <input type="number" min="1" max="100" value={step.pods} onChange={e => change(index, { pods: e.target.value })} /></label>
          <label className="small">Gathering <select aria-label="Gathering" value={step.resourceMode} onChange={e => change(index, { resourceMode: e.target.value as Draft["resourceMode"] })}>
            <option value="none">Mobs only</option><option value="selected">Selected resources</option><option value="all">All resources</option>
          </select></label>
          {step.resourceMode === "selected" && <ResourcePicker key={step.region.trim()} region={step.region.trim()}
            selected={step.resourceIds} onChange={resourceIds => change(index, { resourceIds })} />}
        </>}
        {step.type === "gather" && <label className="small">Resources, one per line (name: quantity)<textarea value={step.items} onChange={e => change(index, { items: e.target.value })} placeholder={"Blé: 100\nOrtie: 50"} /></label>}
        {(step.type === "hunt" || step.type === "craft") && <><label className="small">{step.type === "hunt" ? "Drop" : "Recipe result"} name or ID <input value={step.item} onChange={e => change(index, { item: e.target.value })} /></label><label className="small">{step.type === "hunt" ? "Target in inventory" : "Times to craft"} <input type="number" min="1" value={step.quantity} onChange={e => change(index, { quantity: e.target.value })} /></label></>}
        {step.type === "craft" && <label className="small">Ingredient gathering region <input value={step.region} placeholder="Current region" onChange={e => change(index, { region: e.target.value })} /></label>}
        {step.type === "bank" && <>
          <label className="small">Deposit candidates <select value={step.bankScope} onChange={e => change(index, { bankScope: e.target.value as Draft["bankScope"] })}>
            <option value="resources">Surplus resources</option><option value="selected">Selected items</option>
          </select></label>
          {step.bankScope === "selected" && <label className="small">Items and maximum quantities<textarea value={step.items} onChange={e => change(index, { items: e.target.value })} placeholder="Blé: 50" /></label>}
        </>}
      </div>)}
      <div className="agent-controls"><button className="btn small" onClick={() => setSteps(old => [...old, fresh("gather")])}>+ Add step</button><button className="btn small" disabled={!connected || busy} onClick={() => void start()}>{busy ? "Starting…" : "Start workflow"}</button></div>
      {error && <div className="bad small">{error}</div>}
    </div>}
  </div>;
}
