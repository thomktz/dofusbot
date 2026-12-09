import { useEffect, useMemo, useRef, useState } from "react";
import { Panel } from "./ui";

type AtlasMap = { map_id: number; world_map: number | null; x: number | null; y: number | null; area_name: string | null; subarea_name: string | null; last_seen: number; asset_only?: boolean; route_only?: boolean; resources: { item_id: number; name: string | null; nodes: number; confirmed_nodes?: number; icon_id?: number | null; evidence?: string; last_seen?: number }[]; packs: { server_id?: number; total_level: number | null; last_seen?: number; composition: { name: string | null; level: number | null }[] }[] };
type ResourceSighting = { item_id: number; element_id: number; server_id: number; state: number; last_seen: number };

export function latestResourceSighting(sightings: ResourceSighting[], itemId: number): ResourceSighting | undefined {
  return sightings.filter(item => item.item_id === itemId).reduce<ResourceSighting | undefined>(
    (latest, item) => !latest || item.last_seen > latest.last_seen ? item : latest, undefined);
}

export function atlasSearchText(value: string): string {
  return value.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLocaleLowerCase().trim();
}

export function atlasSightingTime(value?: number): string {
  return value != null && Number.isFinite(value) && value > 0
    ? new Date(value * 1000).toLocaleString() : "time unknown";
}

function ResourceIcon({ iconId }: { iconId?: number | null }) {
  const [failed, setFailed] = useState(false);
  return iconId != null && !failed
    ? <img className="game-item-icon" src={`/assets/items/${iconId}.png`} alt="" onError={() => setFailed(true)} />
    : <span aria-hidden="true">✿</span>;
}

export function MapAtlasPanel({ currentMap, destination: plannedDestination, region }: { currentMap?: number | null; destination?: number | null; region?: string | null }) {
  const [maps, setMaps] = useState<AtlasMap[]>([]);
  const [activeDestination, setActiveDestination] = useState<{ map: number; zone: number | null; autopilot: [number, number] | null } | null>(null);
  const destination = activeDestination?.map ?? plannedDestination;
  const targetZone = activeDestination?.zone ?? null;
  const [query, setQuery] = useState("");
  const [error, setError] = useState("");
  const [selected, setSelected] = useState<number | null>(null);
  const [scanning, setScanning] = useState(false);
  const [scanResult, setScanResult] = useState("");
  const scanActive = useRef(false);
  useEffect(() => () => { scanActive.current = false; }, []);
  const [hints, setHints] = useState<{ element_id: number; item_id: number; name?: string | null }[]>([]);
  const [resourceSightings, setResourceSightings] = useState<ResourceSighting[]>([]);
  useEffect(() => {
    const controller = new AbortController();
    const refresh = () => {
      fetch("/api/navigation/status", { signal: controller.signal })
        .then(response => { if (!response.ok) throw new Error("Navigation unavailable"); return response.json(); })
        .then((value: { state?: string; target_map_id?: number | null; target_zone_id?: number | null; autopilot_coords?: [number, number] | null }) =>
          setActiveDestination(value.state !== "idle" && typeof value.target_map_id === "number"
            ? { map: value.target_map_id, zone: value.target_zone_id ?? null, autopilot: value.autopilot_coords ?? null } : null))
        .catch(error => { if (error.name !== "AbortError") setActiveDestination(null); });
    };
    refresh();
    const timer = window.setInterval(refresh, 2000);
    return () => { window.clearInterval(timer); controller.abort(); };
  }, [currentMap]);
  const scan = async () => {
    if (scanning) { scanActive.current = false; return; }
    if (!region) return;
    scanActive.current = true;
    setScanning(true); setScanResult("");
    try {
      while (scanActive.current) {
        const response = await fetch("/api/map-atlas/scan", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ region }) });
        const data = await response.json() as { indexed?: number; attempted?: number; detail?: string; progress?: { scanned: number; total: number; remaining: number; deferred: number } };
        if (!response.ok) throw new Error(data.detail ?? "Scan failed");
        const progress = data.progress;
        setScanResult(progress ? `${region} · ${progress.scanned}/${progress.total} maps indexed · ${progress.remaining} remaining${progress.deferred ? ` · ${progress.deferred} retry later` : ""} · static hints` : `${region} · indexed ${data.indexed ?? 0} of ${data.attempted ?? 0} maps · static hints`);
        if (!progress || progress.remaining === 0 || !data.attempted) break;
        await new Promise(resolve => window.setTimeout(resolve, 250));
      }
    } catch (err) { setScanResult(err instanceof Error ? err.message : "Scan failed"); }
    finally { scanActive.current = false; setScanning(false); }
  };
  const [route, setRoute] = useState<{ found?: boolean; steps?: { from_map_id: number; to_map_id: number; direction: number; type: number; skill_id: number; criterion: string }[]; positions?: Record<string, { x: number; y: number; world_map: number | null }>; execution?: { ready?: boolean; reason?: string }; reason?: string } | null>(null);
  useEffect(() => {
    if (destination == null || currentMap == null) { setRoute(null); return; }
    const controller = new AbortController();
    setRoute(null);
    const zoneQuery = targetZone == null ? "" : `?target_zone_id=${encodeURIComponent(targetZone)}`;
    fetch(`/api/routes/${destination}${zoneQuery}`, { signal: controller.signal }).then(response => {
      if (!response.ok) throw new Error("Route unavailable");
      return response.json();
    }).then(setRoute).catch(err => { if (err.name !== "AbortError") setRoute({ found: false, reason: "Route unavailable" }); });
    return () => controller.abort();
  }, [destination, currentMap, targetZone]);
  useEffect(() => {
    const controller = new AbortController();
    const refresh = () => {
      const params = new URLSearchParams();
      if (query.trim()) params.set("query", query.trim());
      fetch(`/api/map-atlas${params.size ? `?${params}` : ""}`, { signal: controller.signal }).then(response => {
        if (!response.ok) throw new Error("Atlas unavailable");
        return response.json() as Promise<{ maps: AtlasMap[] }>;
      }).then(data => { setMaps(data.maps); setError(""); }).catch(err => { if (err.name !== "AbortError") setError("Atlas unavailable"); });
    };
    refresh();
    const timer = window.setInterval(refresh, 10_000);
    return () => { window.clearInterval(timer); controller.abort(); };
  }, [currentMap, scanResult, query]);
  const visible = useMemo(() => maps.filter(map => {
    const text = atlasSearchText([map.map_id, map.area_name, map.subarea_name, map.x, map.y, ...map.resources.map(r => r.name), ...map.packs.flatMap(p => p.composition.map(m => m.name))].join(" "));
    return text.includes(atlasSearchText(query));
  }), [maps, query]);
  const currentPosition = currentMap == null ? undefined : route?.positions?.[String(currentMap)];
  const routeFocus: AtlasMap | undefined = !query.trim() && currentMap != null && currentPosition
    ? { map_id: currentMap, ...currentPosition, area_name: null, subarea_name: null, last_seen: 0, route_only: true, resources: [], packs: [] }
    : undefined;
  const focus = visible.find(map => map.map_id === selected) ?? visible.find(map => map.map_id === currentMap) ?? routeFocus ?? visible[0];
  const mapLabel = (mapId: number) => { const map = maps.find(item => item.map_id === mapId); const position = map?.x != null && map.y != null ? map : route?.positions?.[String(mapId)]; return position?.x != null && position.y != null ? `[${position.x}, ${position.y}]${map?.subarea_name ? ` ${map.subarea_name}` : ""}` : `Map ${mapId}`; };
  const regionMaps = focus?.x == null || focus?.y == null ? [] : (focus === routeFocus ? [routeFocus, ...visible] : visible).filter(map => map.world_map === focus.world_map && map.x != null && map.y != null && Math.abs(map.x - focus.x!) <= 8 && Math.abs(map.y - focus.y!) <= 8);
  const plot = (map: { x: number | null; y: number | null }) => ({ x: 190 + (map.x! - focus!.x!) * 22, y: 190 + (map.y! - focus!.y!) * 22 });
  useEffect(() => {
    // Inferences are scoped to a particular map. Clear the previous map's
    // results immediately while the new request is in flight or has failed.
    setHints([]);
    setResourceSightings([]);
    if (!focus) return;
    const controller = new AbortController();
    let request = 0;
    const refresh = () => {
      const current = ++request;
      return fetch(`/api/map-observations?map_id=${focus.map_id}`, { signal: controller.signal }).then(r => {
        if (!r.ok) throw new Error("Map observations unavailable");
        return r.json();
      }).then(data => { if (!controller.signal.aborted && current === request) { setHints(data.inferred_resources ?? []); setResourceSightings(data.map?.resource_states ?? []); } }).catch(() => {});
    };
    refresh();
    const timer = window.setInterval(refresh, 10_000);
    return () => { window.clearInterval(timer); controller.abort(); };
  }, [focus?.map_id, scanResult]);
  return <Panel title="Exploration atlas" right={<span className="tag dim">{visible.length} maps</span>}>
    {destination != null && <div className="atlas-route"><b>{activeDestination?.autopilot ? `Autopilot to [${activeDestination.autopilot.join(", ")}]` : "Planned route"}</b><span>{currentMap != null ? mapLabel(currentMap) : "Current map"} → {mapLabel(destination)}{targetZone != null ? " · specific map area" : ""}</span><small>{route?.steps ? `${route.steps.length} map transitions${route.execution?.ready === false && route.steps.length ? ` · ${route.execution.reason ?? "first transition not ready"}` : ""}` : route?.reason ?? "Calculating route…"}</small>{route?.steps?.some(step => Boolean(step.criterion?.trim())) && <small>Some graph transitions have conditions that are not verified here.</small>}{Boolean(route?.steps?.length) && <details><summary>Show transitions</summary>{route!.steps!.map((step, index) => <div key={`${step.from_map_id}:${step.to_map_id}:${index}`} className="atlas-route-step"><span>{step.skill_id > 0 ? "◇" : step.type === 8 ? "⌖" : ({ 0: "→", 2: "↓", 4: "←", 6: "↑" } as Record<number, string>)[step.direction] ?? "◇"} {mapLabel(step.to_map_id)}</span>{step.criterion?.trim() && <small>Conditional</small>}</div>)}</details>}</div>}
    <div className="atlas-search"><input value={query} onChange={event => setQuery(event.target.value)} placeholder="Search regions, resources or monsters" aria-label="Search atlas" /><button className="btn small" disabled={!region && !scanning} onClick={() => void scan()}>{scanning ? "Stop after batch" : "Scan region"}</button></div>
    {scanResult && <small className="dim">{scanResult}</small>}
    {regionMaps.length > 0 && <svg className="atlas-region" viewBox="0 0 380 380" role="img" aria-label="Regional map of recorded sightings">
      <defs><pattern id="atlas-grid" width="22" height="22" patternUnits="userSpaceOnUse"><path d="M 22 0 L 0 0 0 22" fill="none" stroke="#263645" strokeWidth=".7" /></pattern></defs><rect width="380" height="380" fill="url(#atlas-grid)" />
      {route?.steps?.map((step, index) => { const from = regionMaps.find(map => map.map_id === step.from_map_id) ?? route.positions?.[String(step.from_map_id)], to = regionMaps.find(map => map.map_id === step.to_map_id) ?? route.positions?.[String(step.to_map_id)]; if (!from || !to || from.x == null || from.y == null || to.x == null || to.y == null || from.world_map !== focus?.world_map || to.world_map !== focus?.world_map) return null; const a = plot(from), b = plot(to); return <line key={index} x1={a.x} y1={a.y} x2={b.x} y2={b.y} stroke="#66b9fa" strokeWidth="3" />; })}
      {regionMaps.map(map => { const p = plot(map); const color = map.map_id === currentMap ? "#63b6ff" : map.map_id === destination ? "#f5c76d" : map.asset_only ? "#6d7990" : "#62c595"; return <g key={map.map_id} role="button" tabIndex={0} aria-label={`Map ${mapLabel(map.map_id)}`} onClick={() => setSelected(map.map_id)} onKeyDown={event => { if (event.key === "Enter" || event.key === " ") setSelected(map.map_id); }}><title>{`${mapLabel(map.map_id)} · ${map.resources.length} resources · ${map.packs.length} packs`}</title><circle cx={p.x} cy={p.y} r={map.map_id === focus?.map_id ? 8 : 5} fill={color} stroke="#d7e8f3" strokeWidth={map.map_id === focus?.map_id ? 2 : .5} /></g>; })}
    </svg>}
    {error ? <div className="dim small">{error}</div> : !visible.length ? <div className="dim small">No matching observed maps.</div> : <div className="atlas-layout">
      <div className="atlas-list">{visible.map(map => <button key={map.map_id} className={`atlas-map ${map.map_id === focus?.map_id ? "selected" : ""}`} onClick={() => setSelected(map.map_id)}><strong>{map.x == null || map.y == null ? "Unknown position" : `[${map.x}, ${map.y}]`}</strong><span>{map.subarea_name ?? map.area_name ?? "Unknown region"}</span><small>{map.map_id === currentMap ? "● Current" : map.map_id === destination ? "→ Destination" : `${map.resources.length} resources · ${map.packs.length} pack types`}</small></button>)}</div>
      {focus && <div className="atlas-detail"><div className="atlas-heading"><div><strong>{focus.subarea_name ?? focus.area_name ?? "Map"}</strong><small>{focus.x == null ? "Position unknown" : `[${focus.x}, ${focus.y}]`} · map {focus.map_id}</small></div><span className="tag dim">{focus.route_only ? "Graph position" : focus.asset_only ? "Asset hints" : "Historical"}</span></div><div className="atlas-section"><b>Resources</b>{focus.resources.length ? focus.resources.map(resource => { const sighting = latestResourceSighting(resourceSightings, resource.item_id); return <div key={resource.item_id}><span className="atlas-resource-name"><ResourceIcon key={resource.icon_id ?? "none"} iconId={resource.icon_id} />{resource.name ?? `Item ${resource.item_id}`}</span><small>{sighting ? `One node ${sighting.state === 0 ? "ready" : "not ready"} when observed · ${sighting.server_id ? `server ${sighting.server_id}` : "server unknown"} · ${atlasSightingTime(sighting.last_seen)}` : `${resource.nodes} ${resource.evidence === "asset_hint" ? "possible · asset scanned" : resource.confirmed_nodes === 0 ? "older unverified · last seen" : "locations · last seen"} ${atlasSightingTime(resource.last_seen)}`}</small></div>; }) : <p>No resources recorded</p>}{hints.filter(hint => !focus.resources.some(resource => resource.item_id === hint.item_id)).map(hint => <div key={hint.element_id}><span>◇ {hint.name ?? `Item ${hint.item_id}`}</span><small>Possible · asset</small></div>)}</div><div className="atlas-section"><b>Monster packs</b>{focus.packs.length ? focus.packs.map((pack, index) => <div key={index}><span>⚔ {pack.composition.map(m => m.name ?? "Unknown").join(", ")}</span><small>{pack.total_level != null ? `Lv ${pack.total_level}` : "Level unknown"} · {pack.server_id ? `server ${pack.server_id}` : "server unknown"} · last seen {atlasSightingTime(pack.last_seen)}</small></div>) : <p>No packs recorded</p>}</div><small className="dim">{focus.route_only ? "Position from installed map data" : `${focus.asset_only ? "Assets scanned" : "Last observed"} ${new Date(focus.last_seen * 1000).toLocaleString()} · spawns may have changed`}</small></div>}
    </div>}
  </Panel>;
}
