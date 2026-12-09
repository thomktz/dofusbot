import { useEffect, useRef, useState } from "react";
import type { NetworkScanResult } from "../protocol";
import { GameWindowPreview } from "./GameWindowPreview";
import { monsterPortraitUrl, Panel } from "./ui";

type Actor = { id: number; kind: string; name?: string | null; cell?: number | null; alive?: boolean; metadata?: { monster_id?: number; members?: { monster_id: number; name?: string | null }[] } };
type World = {
  map_id?: number | null;
  actors?: Record<string, Actor>;
  interactives?: Record<string, { id: number; cell?: number | null; available?: boolean | null; name?: string | null; details?: { resource_name?: string | null; resource_id?: number | null; icon_id?: number | null; state?: number | null } }>;
  movement_paths?: { actor_id?: number; cells?: number[] }[];
  cells?: Record<string, { movable?: boolean | null; obstacle?: boolean; start_team?: string | null }>;
};

const WIDTH = 720;
const HEIGHT = 460;
const HALF_W = 23.5;
const HALF_H = 10.25;
const CELL_COUNT = 560;

function point(cell: number) {
  const row = Math.floor(cell / 14), col = cell % 14;
  return { x: 38 + (2 * col + row % 2) * HALF_W, y: 29 + row * HALF_H };
}

type Target = { cell: number; label: string; kind: "cell" | "blocked" | "mob" | "npc" | "interactive" | "depleted"; entityId?: number; interactiveId?: number };
export function resourceDetails(details?: { resource_name?: string | null; resource_id?: number | null; icon_id?: number | null; state?: number | null }) {
  return { name: details?.resource_name, iconId: details?.icon_id, depleted: details?.resource_id != null && details.state != null && details.state !== 0 };
}

function diamond(ctx: CanvasRenderingContext2D, x: number, y: number) {
  ctx.beginPath();
  ctx.moveTo(x, y - HALF_H);
  ctx.lineTo(x + HALF_W, y);
  ctx.lineTo(x, y + HALF_H);
  ctx.lineTo(x - HALF_W, y);
  ctx.closePath();
}

function actorPortrait(actor: Actor) {
  const id = actor.metadata?.monster_id ?? actor.metadata?.members?.[0]?.monster_id;
  return id != null ? monsterPortraitUrl(id) : undefined;
}

function actorLabel(actor: Actor) {
  return (actor.name ?? actor.metadata?.members?.map(member => member.name).filter(Boolean).join(", "))
    || (actor.kind === "npc" ? "NPC" : "Monster pack");
}

export function WorldMapPanel({ result, profileId, onMove, onCell, onMob, onNpc, onInteractive }: { result: NetworkScanResult | null; profileId?: string | null; onMove: (direction: "up" | "down" | "left" | "right") => void; onCell: (cell: number) => void; onMob: (entityId: number) => void; onNpc: (entityId: number, cell: number) => void; onInteractive: (id: number, cell: number) => void }) {
  const rawWorld = result?.world as World | undefined;
  const inFight = Boolean(result?.fight?.active);
  const mapId = (inFight ? result?.fight?.map_id ?? result?.fight_map_id : result?.map_id) ?? null;
  const terrain = result?.terrain;
  const world = mapId != null && rawWorld?.map_id === mapId ? rawWorld : undefined;
  const walkableCells = terrain?.map_id === mapId ? terrain?.walkable_cells : undefined;
  const actors = Object.values(world?.actors ?? {}).filter(actor => actor.alive !== false && actor.cell != null);
  const interactives = Object.values(world?.interactives ?? {}).filter(item => item.cell != null).map(item => {
    const resource = resourceDetails(item.details);
    return { ...item, resource, icon: resource.iconId != null ? `/assets/items/${resource.iconId}.png` : undefined };
  });
  const characterId = result?.character?.entity_id;
  const paths = (world?.movement_paths ?? []).filter(path => characterId != null && path.actor_id === characterId);
  const cells = world?.cells ?? {};
  const walkable = new Set(walkableCells);
  const holes = new Set(terrain?.holes);
  const isBlocked = (cell: number) => !walkable.has(cell) || cells[cell]?.obstacle || cells[cell]?.movable === false;
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const iconCache = useRef(new Map<string, HTMLImageElement>());
  const [, setIconRevision] = useState(0);
  const [view, setView] = useState<"terrain" | "game">("terrain");
  const [hover, setHover] = useState<(Target & { mapId: number | null }) | null>(null);
  const visibleHover = hover?.mapId === mapId ? hover : null;
  const iconSources = [...new Set([...interactives.map(item => item.icon), ...actors.map(actorPortrait)].filter((url): url is string => !!url))].sort().join(" ");
  useEffect(() => {
    const sources = new Set(view === "terrain" && iconSources ? iconSources.split(" ") : []);
    for (const url of iconCache.current.keys()) {
      if (!sources.has(url)) iconCache.current.delete(url);
    }
    const pending: HTMLImageElement[] = [];
    const redraw = () => setIconRevision(value => value + 1);
    for (const url of sources) {
      let icon = iconCache.current.get(url);
      if (!icon) {
        icon = new Image();
        iconCache.current.set(url, icon);
        icon.src = url;
      }
      if (!icon.complete) {
        pending.push(icon);
        icon.addEventListener("load", redraw);
      }
    }
    return () => { for (const icon of pending) icon.removeEventListener("load", redraw); };
  }, [iconSources, view]);

  useEffect(() => {
    const canvas = canvasRef.current;
    const ctx = canvas?.getContext("2d");
    if (!canvas || !ctx) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    if (canvas.width !== WIDTH * dpr || canvas.height !== HEIGHT * dpr) {
      canvas.width = Math.round(WIDTH * dpr);
      canvas.height = Math.round(HEIGHT * dpr);
    }
    ctx.setTransform(canvas.width / WIDTH, 0, 0, canvas.height / HEIGHT, 0, 0);
    const background = ctx.createRadialGradient(WIDTH / 2, HEIGHT / 2, 45, WIDTH / 2, HEIGHT / 2, WIDTH / 2);
    background.addColorStop(0, "#272f27");
    background.addColorStop(1, "#101914");
    ctx.fillStyle = background;
    ctx.fillRect(0, 0, WIDTH, HEIGHT);
    for (let id = 0; id < CELL_COUNT; id++) {
      if (holes.has(id)) continue;
      const p = point(id), cell = cells[id];
      diamond(ctx, p.x, p.y);
      ctx.fillStyle = isBlocked(id) ? "#352e27" : id % 3 === 0 ? "#62694a" : "#596246";
      ctx.strokeStyle = "#222b21";
      ctx.lineWidth = 0.9;
      ctx.fill();
      ctx.stroke();
      if (cell?.start_team) {
        ctx.fillStyle = cell.start_team === "red" ? "#b75148aa" : "#4c8ec5aa";
        ctx.fill();
      }
    }

    const playerPath = paths[paths.length - 1]?.cells ?? [];
    if (!inFight && playerPath.length > 1) {
      ctx.beginPath();
      for (const [index, cell] of playerPath.entries()) {
        const p = point(cell);
        if (index) ctx.lineTo(p.x, p.y);
        else ctx.moveTo(p.x, p.y);
      }
      ctx.strokeStyle = "#b8da89";
      ctx.lineWidth = 2;
      ctx.stroke();
    }
    if (visibleHover) {
      const { x, y } = point(visibleHover.cell);
      diamond(ctx, x, y);
      ctx.strokeStyle = "#f4e4b7";
      ctx.lineWidth = 1.5;
      ctx.stroke();
    }

    function pin(x: number, y: number, color: string, fallback: string, url?: string, faded = false) {
      if (!ctx) return;
      ctx.save();
      ctx.globalAlpha = faded ? 0.6 : 1;
      const icon = url ? iconCache.current.get(url) : undefined;
      ctx.beginPath();
      ctx.arc(x, y, 10.5, 0, Math.PI * 2);
      ctx.fillStyle = "#1e241d";
      ctx.fill();
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.6;
      ctx.stroke();
      if (icon?.naturalWidth) {
        const scale = 23 / Math.max(icon.naturalWidth, icon.naturalHeight);
        const w = icon.naturalWidth * scale, h = icon.naturalHeight * scale;
        ctx.drawImage(icon, x - w / 2, y - h / 2, w, h);
      } else {
        ctx.fillStyle = color;
        ctx.font = "bold 12px sans-serif";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(fallback, x, y);
      }
      ctx.restore();
    }

    for (const item of interactives) {
      if (item.available === false && !item.resource.depleted) continue;
      const p = point(item.cell!);
      pin(p.x, p.y, "#dcc078", "✦", item.icon, item.resource.depleted);
    }
    for (const actor of actors) {
      const p = point(actor.cell!);
      if (actor.id === characterId) pin(p.x, p.y, "#a9e3ff", "●");
      else if (actor.kind === "monster_group" || actor.kind === "monster") pin(p.x, p.y, "#e38770", "⚔", actorPortrait(actor));
      else if (actor.kind === "npc") pin(p.x, p.y, "#ddc2ef", "!", actorPortrait(actor));
    }
  });

  function targetAt(clientX: number, clientY: number): Target | null {
    const canvas = canvasRef.current;
    if (!canvas || !world) return null;
    const rect = canvas.getBoundingClientRect();
    const x = (clientX - rect.left) * WIDTH / rect.width;
    const y = (clientY - rect.top) * HEIGHT / rect.height;
    const distance = (cell: number) => { const p = point(cell); return Math.hypot(p.x - x, p.y - y); };
    const markers: Target[] = [];
    for (const actor of actors) {
      const cell = actor.cell!;
      if (actor.kind === "monster_group" || actor.kind === "monster") markers.push({ kind: "mob", entityId: actor.id, cell, label: actorLabel(actor) });
      if (actor.kind === "npc") markers.push({ kind: "npc", entityId: actor.id, cell, label: actorLabel(actor) });
    }
    for (const item of interactives) if (item.available !== false || item.resource.depleted) {
      markers.push({ kind: item.resource.depleted ? "depleted" : "interactive", interactiveId: item.id, cell: item.cell!, label: item.resource.name ?? item.name ?? "Interactive" });
    }
    const nearest = markers.filter(marker => distance(marker.cell) <= 11).sort((a, b) => distance(a.cell) - distance(b.cell))[0];
    if (nearest) return nearest;
    for (let cell = 0; cell < CELL_COUNT; cell++) {
      const p = point(cell);
      if (Math.abs(x - p.x) / HALF_W + Math.abs(y - p.y) / HALF_H > 1) continue;
      if (holes.has(cell)) return null;
      if (isBlocked(cell)) return { kind: "blocked", cell, label: `Blocked cell ${cell}` };
      return { kind: "cell", cell, label: `Cell ${cell}` };
    }
    return null;
  }

  function activate(target: Target | null) {
    if (!target || target.kind === "blocked" || target.kind === "depleted") return;
    if (target.kind === "mob" && target.entityId != null) onMob(target.entityId);
    else if (target.kind === "npc" && target.entityId != null) onNpc(target.entityId, target.cell);
    else if (target.kind === "interactive" && target.interactiveId != null) onInteractive(target.interactiveId, target.cell);
    else onCell(target.cell);
  }

  const position = result?.map_position;
  const title = inFight ? "Fight map" : position?.subarea_name ?? position?.area_name ?? "Current map";
  const hoverLabels = { mob: "Attack pack", npc: "Talk", interactive: "Use", depleted: "Depleted", blocked: "Not walkable", cell: "Move here" };
  return <Panel title={title} className="world-map-panel">
    <div className="world-map-toolbar">
      <span>{!inFight && position ? `[${position.x}, ${position.y}]` : mapId != null ? `Map ${mapId}` : ""}</span>
      <div role="group" aria-label="Map view">
        <button className="btn small" aria-pressed={view === "terrain"} onClick={() => { setView("terrain"); setHover(null); }}>Terrain</button>
        <button className="btn small" aria-pressed={view === "game"} onClick={() => setView("game")}>Game</button>
      </div>
    </div>
    {view === "game" ? <GameWindowPreview key={profileId ?? "local"} profileId={profileId} scene={mapId} />
      : world && walkableCells ? <>
        <canvas ref={canvasRef} className="world-map-canvas" aria-label="Interactive terrain map"
          onMouseMove={event => {
            const target = targetAt(event.clientX, event.clientY);
            setHover(previous => target?.kind === previous?.kind && target?.cell === previous?.cell && target?.label === previous?.label && previous?.mapId === mapId
              ? previous : target && { ...target, mapId });
          }}
          onMouseLeave={() => setHover(null)}
          onClick={event => activate(targetAt(event.clientX, event.clientY))} />
        <div className="world-map-footer">
          <div className="world-map-readout">{visibleHover
            ? <><b>{visibleHover.label}</b><small>{hoverLabels[visibleHover.kind]}</small></>
            : <span className="world-map-legend"><span>● You</span><span>✦ Resources</span><span>⚔ Monsters</span><span>! NPCs</span></span>}</div>
          {!inFight && <div className="world-map-directions" aria-label="Move to adjacent map">
            {([["left", "←"], ["up", "↑"], ["down", "↓"], ["right", "→"]] as const).map(([direction, glyph]) =>
              <button key={direction} className="btn small" aria-label={`Move ${direction}`} onClick={() => onMove(direction)}>{glyph}</button>)}
          </div>}
        </div>
      </> : <div className="empty">{inFight ? "Waiting for fight terrain." : mapId != null ? "Terrain unavailable for this map." : "Waiting for live map data."}</div>}
  </Panel>;
}
