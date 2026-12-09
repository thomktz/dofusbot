import { useEffect, useState } from "react";
import type { NetworkChallenge, NetworkFightSnapshot, NetworkScanResult, NetworkScanStatus } from "../protocol";
import { MonsterPortrait, Panel } from "./ui";

export function FightPolicyPicker({ autoFight, inFight }: {
  autoFight?: NetworkScanStatus["auto_fight"];
  inFight: boolean;
}) {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");

  async function changePolicy(policy: string) {
    setPending(true);
    setError("");
    try {
      const response = await fetch("/api/fight/policy", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ policy }),
      });
      if (!response.ok) throw new Error((await response.json()).detail || "Could not switch combat models.");
    } catch (error) {
      setError(error instanceof Error ? error.message : "Could not switch combat models.");
    } finally {
      setPending(false);
    }
  }

  return <Panel title="Combat model">
    <select aria-label="Combat model" value={autoFight?.policy ?? "solver"} disabled={pending || inFight}
      onChange={event => void changePolicy(event.target.value)}>
      <option value="solver">Solver</option>
      <option value="rl">Trained model</option>
    </select>
    {(pending || inFight || error) && <div className="dim small" role="status">
      {error || (pending ? "Loading model…" : "Switch models between fights.")}
    </div>}
    {autoFight?.policy === "rl" && autoFight.fallback && <div className="dim small">Solver fallback · {autoFight.fallback}</div>}
  </Panel>;
}

function ChallengeDetails({ item }: { item: NetworkChallenge }) {
  const [info, setInfo] = useState<{ name?: string | null; description?: string | null }>({});
  useEffect(() => { let alive = true; fetch(`/api/challenges/${item.id}`).then(r => r.ok ? r.json() : {}).then(data => { if (alive) setInfo(data); }).catch(() => {}); return () => { alive = false; }; }, [item.id]);
  return <div title={info.description ?? ""}>{info.name ?? `Challenge ${item.id}`} · XP +{item.xp_bonus ?? 0}% · drop +{item.drop_bonus ?? 0}%{item.success != null ? (item.success ? " · complete" : " · failed") : ""}</div>;
}

function Bar({ value, max, tone }: { value?: number | null; max?: number | null; tone: string }) {
  const known = value != null && max != null && max > 0;
  const pct = known ? Math.max(0, Math.min(100, (value! / max!) * 100)) : 0;
  return <div className="fight-stat-bar"><div className={`fight-stat-fill ${tone}`} style={{ width: `${pct}%` }} /><span>{known ? `${value}/${max}` : "? / ?"}</span></div>;
}

export function FightStatusPanel({ result, autoFight, onAutoFight, onStopAutoFight }: { result: NetworkScanResult | null; autoFight?: NetworkScanStatus["auto_fight"]; onAutoFight: () => void; onStopAutoFight: () => void }) {
  const fight = result?.fight as NetworkFightSnapshot | undefined;
  if (!fight?.active) return null;
  const fighters = fight.fighters ?? [];
  const self = fighters.find(f => f.id > 0);
  const enemies = fighters.filter(f => f.id < 0 || f.team === 1);
  const label = (f: typeof fighters[number]) => f.name ?? (f.monster_id ? `monster ${f.monster_id}` : `actor ${f.id}`);
  return <Panel title="Live fight" right={<div className="row-gap"><span className="tag warn">{fight.phase}{fight.turn != null ? ` · T${fight.turn}` : ""}</span><button className="btn small primary" disabled={autoFight?.enabled} onClick={onAutoFight}>{autoFight?.enabled ? "Auto-fight armed" : "Auto-fight"}</button><button className="btn small" disabled={!autoFight?.enabled} onClick={onStopAutoFight}>Stop</button></div>}>
    <div className="fight-status-head mono small">map {fight.map_id ?? "—"} · {enemies.filter(f => f.alive !== false).length} alive enemy/enemies · {fight.events.length} live events</div>
    {(fight.challenges?.length || fight.challenge_proposals?.length) ? <div className="small"><strong>Challenges · observed only</strong>{(fight.challenges?.length ? fight.challenges : fight.challenge_proposals ?? []).map(item => <ChallengeDetails key={item.id} item={item} />)}</div> : null}
    <div className={`fight-run-status ${["blocked", "error"].includes(autoFight?.state ?? "") ? "is-error" : ""}`} aria-live="polite">
      <div className="fight-run-heading"><strong>Auto-fight · {autoFight?.state ?? "idle"}</strong>{autoFight?.points && autoFight.enabled && <span>{autoFight.points.pa} PA · {autoFight.points.pm} PM{autoFight.points.range ? ` · ${autoFight.points.range > 0 ? "+" : ""}${autoFight.points.range} PO` : ""}</span>}</div>
      <div>{autoFight?.detail || "Ready when you start auto-fight."}</div>
      {autoFight?.enabled && (autoFight.plan?.length ?? 0) > 0 && <div className="fight-run-plan"><div className="dim small">Current turn plan · recalculated after each confirmed action</div><ol>{autoFight.plan?.map((step, index) => <li key={`${index}-${step}`}>{step}</li>)}</ol></div>}
    </div>
    {((autoFight?.modelled_spells?.length ?? 0) > 0 || (autoFight?.unmodelled_spells?.length ?? 0) > 0) && <details className="small"><summary>Fight spells · {autoFight?.modelled_spells?.length ?? 0} usable · {autoFight?.unmodelled_spells?.length ?? 0} not modelled</summary>{autoFight?.modelled_spells?.map(spell => <div key={spell.id ?? spell.name}>{spell.name} · {spell.ap} PA · range {spell.range} · key {spell.key}{(spell.unmodelled_effects?.length ?? 0) > 0 && " · some effects not modelled"}</div>)}{autoFight?.unmodelled_spells?.map(spell => <div className="dim" key={spell.id}>{spell.name ?? `Spell ${spell.id}`} · {spell.reason}</div>)}</details>}
    {self && <div className="fight-fighter self"><div><strong>{label(self)}</strong><span className="mono small">cell {self.cell ?? "?"} · PA {self.pa ?? "?"} · PM {self.pm ?? "?"}</span></div><Bar value={self.hp} max={self.hp_max} tone="ally" /></div>}
    <div className="fight-enemies">{enemies.map(enemy => <div className={`fight-fighter ${enemy.alive === false ? "dead" : ""}`} key={enemy.id}>
      <div><strong className="fight-fighter-name"><MonsterPortrait id={enemy.monster_id} />{label(enemy)}</strong><span className="mono small">{enemy.level != null ? `level ${enemy.level}` : ""} · cell {enemy.cell ?? "?"} · {enemy.alive === false ? "DEAD" : `PA ${enemy.pa ?? "?"} · PM ${enemy.pm ?? "?"}`}</span></div>
      <Bar value={enemy.hp} max={enemy.hp_max} tone="enemy" />
    </div>)}</div>
    <div className="dim small">Auto-fight skips challenges, presses Prêt, then chooses from this character’s modelled spells one confirmed action at a time. A `?` means the current fight messages have not exposed that value yet.</div>
  </Panel>;
}
