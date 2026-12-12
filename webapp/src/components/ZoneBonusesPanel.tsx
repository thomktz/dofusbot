import { useEffect, useState } from "react";
import { Panel } from "./ui";

type Zone = {
  subarea_id: number;
  subarea_name: string;
  area_name: string | null;
  level: number;
  bonus_percent: number;
  dungeon: boolean;
};

type BonusSnapshot = {
  observed: boolean;
  observed_at: number | null;
  profile_id?: string | null;
  zones: Zone[];
  candidates: (Zone & {
    observed_maps: number;
    waypoint: { map_id: number; x: number | null; y: number | null };
  })[];
};

export function ZoneBonusesPanel({ profileId }: { profileId?: string | null }) {
  const [min, setMin] = useState("40");
  const [max, setMax] = useState("80");
  const [dungeons, setDungeons] = useState(false);
  const [result, setResult] = useState<{ key: string; data?: BonusSnapshot; error?: string }>();
  const valid = min !== "" && max !== "" && Number.isInteger(Number(min)) && Number.isInteger(Number(max))
    && Number(min) >= 1 && Number(min) <= Number(max) && Number(max) <= 200;
  const key = `${profileId ?? ""}:${min}:${max}:${dungeons}`;
  useEffect(() => {
    if (!valid) return;
    const controller = new AbortController();
    const query = new URLSearchParams({ min_level: min, max_level: max, include_dungeons: String(dungeons) });
    async function read() {
      try {
        const response = await fetch(`/api/world/xp-bonuses?${query}`, { signal: controller.signal });
        if (!response.ok) throw new Error(`Could not read zone bonuses (HTTP ${response.status}).`);
        const data = await response.json() as BonusSnapshot;
        if (!controller.signal.aborted && (!profileId || !data.observed || data.profile_id === profileId)) {
          setResult({ key, data });
        }
      } catch (error) {
        if (!controller.signal.aborted) setResult({ key, error: String(error) });
      }
    }
    void read();
    const poll = window.setInterval(() => void read(), 10_000);
    return () => { controller.abort(); window.clearInterval(poll); };
  }, [key, valid, min, max, dungeons, profileId]);

  const current = result?.key === key ? result : undefined;
  const data = current?.data;
  const timestamp = data?.observed_at != null
    ? new Date(data.observed_at * 1000).toLocaleString(undefined, { dateStyle: "short", timeStyle: "short" })
    : null;
  return <Panel title="Zone XP bonuses" right={timestamp ? <span>Last server update {timestamp}</span> : undefined}>
    <div className="zone-bonuses-filters">
      <label>Min. level <input type="number" min={1} max={200} value={min} onChange={event => setMin(event.target.value)} /></label>
      <label>Max. level <input type="number" min={1} max={200} value={max} onChange={event => setMax(event.target.value)} /></label>
      <label><input type="checkbox" checked={dungeons} onChange={event => setDungeons(event.target.checked)} /> Include dungeons</label>
    </div>
    {!valid ? <p role="status">Choose an ordered level range between 1 and 200.</p>
      : current?.error ? <p role="status">{current.error}</p>
      : !data ? <p role="status">Reading zone bonuses…</p>
      : !data.observed ? <p role="status">Waiting for the server’s zone bonus data for this character.</p>
      : data.zones.length === 0 ? <p role="status">No recorded zones in this level range.</p>
      : <div className="zone-bonuses-table">
          {!timestamp && <p role="status">Capture time unavailable.</p>}
          <h3>Farming candidates</h3>
          {data.candidates.length ? <ul>
            {data.candidates.map(zone => <li key={zone.subarea_id}>
              <strong>{zone.subarea_name}</strong> · +{zone.bonus_percent}% XP · level {zone.level}
              <small> · {zone.observed_maps} {zone.observed_maps === 1 ? "map" : "maps"} with past 2–3 mob sightings
                {zone.waypoint.x != null && zone.waypoint.y != null
                  ? ` · last seen at [${zone.waypoint.x}, ${zone.waypoint.y}]` : ""}</small>
            </li>)}
          </ul> : <p role="status">No boosted outdoor zones with suitable recorded packs.</p>}
          <table>
            <thead><tr><th scope="col">Zone</th><th scope="col">Level</th><th scope="col">XP</th></tr></thead>
            <tbody>{data.zones.map(zone => <tr key={zone.subarea_id}>
              <td>{zone.subarea_name}{zone.dungeon && <small> · Dungeon</small>}</td>
              <td>{zone.level}</td>
              <td>{zone.bonus_percent > 0 ? "+" : ""}{zone.bonus_percent}%</td>
            </tr>)}</tbody>
          </table>
        </div>}
  </Panel>;
}
