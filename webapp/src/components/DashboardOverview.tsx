import type { GameState, NetworkScanResult } from "../protocol";
import { levelExperience } from "../experience";

function Progress({ value, max, tone, label }: { value?: number | null; max?: number | null; tone: string; label: string }) {
  const pct = value != null && max ? Math.max(0, Math.min(100, value / max * 100)) : 0;
  const display = value != null && max ? `${value.toLocaleString()} / ${max.toLocaleString()}` : "—";
  return <div className={`dash-meter ${tone}`}><div className="dash-meter-label"><span>{label}</span><strong>{display}</strong></div><div className="dash-progress"><i className={tone} style={{ width: `${pct}%` }} /></div></div>;
}

export function DashboardOverview({ game, result }: { game: GameState | null; result: NetworkScanResult | null }) {
  const fight = result?.fight?.active ? result.fight : null;
  const self = fight?.fighters.find(f => f.id === result?.character?.entity_id);
  const netChar = result?.character;
  const name = netChar?.name ?? game?.character.name ?? self?.name ?? "Your character";
  const level = netChar?.level ?? game?.character.level ?? null;
  const hp = self?.hp ?? netChar?.hp ?? game?.character.hp ?? null;
  const hpMax = self?.hp_max ?? netChar?.hp_max ?? game?.character.hp_max ?? null;
  const pa = self?.pa ?? netChar?.pa ?? game?.character.pa ?? null;
  const pm = self?.pm ?? netChar?.pm ?? game?.character.pm ?? null;
  const xp = levelExperience(netChar);
  return <section className="dashboard-overview" data-testid="dashboard-overview">
    <div className="dash-hero">
      <div className="dash-avatar" aria-label="Character crest"><span>{name.slice(0, 1).toUpperCase()}</span><b>{level ?? "—"}</b></div>
      <div className="dash-character">
        <div className="dash-identity"><strong>{name}</strong><span>{level != null ? `Level ${level}` : "Level —"} <i aria-hidden="true">·</i> {fight ? `In combat · turn ${fight.turn ?? "—"}` : result ? "Exploring" : "Waiting for game"}</span></div>
        <Progress value={hp} max={hpMax} tone="hp" label="Health" />
        <Progress value={xp?.value} max={xp?.max} tone="xp" label="Level XP" />
      </div>
      <div className="dash-action-points"><div className="dash-orb pa"><span>PA</span><b>{pa ?? "—"}</b></div><div className="dash-orb pm"><span>PM</span><b>{pm ?? "—"}</b></div></div>
    </div>
  </section>;
}
