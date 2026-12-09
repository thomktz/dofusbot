import { useCallback, useEffect, useMemo, useState } from "react";
import type { NetworkScanResult } from "../protocol";
import { Panel } from "./ui";
import { AuctionArbitrage } from "./AuctionArbitrage";

type Lot = { gid: number; name: string; quantity: number; price: number; weight_freed: number };
type Preview = { state: string; reason?: string | null; slots_available?: number; total_weight?: number; total_asking?: number; listings: Lot[]; unpriced?: {gid: number; name: string}[] };
type Sale = { state: string; detail: string; sold?: Lot[]; navigation?: {state: string; detail: string} | null };

export function AuctionPanel({ result, live }: { result: NetworkScanResult | null; live: boolean }) {
  const market = result?.market;
  const open = live && market?.open === true;
  const [view, setView] = useState<"sell" | "arbitrage">("sell");
  const [preview, setPreview] = useState<Preview | null>(null);
  const [sale, setSale] = useState<Sale | null>(null);
  const [error, setError] = useState("");
  const items = useMemo(() => new Map((result?.inventory?.objects ?? []).filter(x => x.gid != null).map(x => [x.gid!, x])), [result?.inventory?.objects]);
  const refresh = useCallback(async () => {
    try {
      const [statusResponse, planResponse] = await Promise.all([fetch("/api/auction/status"), fetch("/api/auction/preview")]);
      if (!statusResponse.ok || !planResponse.ok) throw new Error("Auction data is unavailable");
      setSale(await statusResponse.json());
      setPreview(await planResponse.json());
      setError("");
    } catch (err) { setError(err instanceof Error ? err.message : "Auction data is unavailable"); }
  }, []);
  useEffect(() => {
    if (view !== "sell") return;
    void refresh();
    const timer = window.setInterval(() => void refresh(), open ? 2500 : 7000);
    return () => window.clearInterval(timer);
  }, [refresh, open, view]);
  async function action(command: "start" | "stop" | "go" | "scan") {
    try {
      const response = await fetch(`/api/auction/${command}`, { method: "POST" });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail ?? "Auction action failed");
      if (command === "go") setSale(current => ({...(current ?? {state: "idle", detail: "Ready"}), navigation: data}));
      else setSale(data);
      setError("");
    } catch (err) { setError(err instanceof Error ? err.message : "Auction action failed"); }
  }
  const groups = useMemo(() => {
    const grouped = new Map<string, Lot & { count: number }>();
    for (const lot of preview?.listings ?? []) {
      const key = `${lot.gid}:${lot.quantity}:${lot.price}`;
      const entry = grouped.get(key);
      if (entry) entry.count++; else grouped.set(key, { ...lot, count: 1 });
    }
    return [...grouped.values()];
  }, [preview]);
  return <Panel title="Auction house" className="auction-panel" right={<span className={`auction-badge ${open ? "open" : ""}`}><i />{open ? "SELLING" : "IDLE"}</span>}>
    <nav className="auction-views" aria-label="Auction views">
      <button type="button" className="btn" aria-pressed={view === "sell"} onClick={() => setView("sell")}>Sell resources</button>
      <button type="button" className="btn" aria-pressed={view === "arbitrage"} onClick={() => setView("arbitrage")}>Arbitrage</button>
    </nav>
    {view === "arbitrage" ? <AuctionArbitrage /> : !open ? <div className="auction-idle"><div className="auction-idle-icon">⚖</div><strong>{market?.house_open ? "Auction house open" : "Auction house closed"}</strong><span>{market?.house_open ? "Open Vente to plan and list resources." : "Travel to the Astrub resource market and open Vente."}</span><button className="btn auction-start" disabled={!live || sale?.navigation?.state === "running"} onClick={() => void action("go")}>{market?.house_open ? "Open Vente" : "⌖ Go to Astrub market"}</button>{sale?.navigation?.detail && <span role="status">{sale.navigation.detail}</span>}{error && <span role="alert" className="auction-error">{error}</span>}</div> : <>
      <div className="auction-hero"><div><span className="auction-kicker">RESOURCE MARKET</span><h2>Sell resources</h2><p>Plan lots around available slots and inventory weight.</p></div><div className="auction-actions">{sale?.state === "running" ? <button className="btn auction-stop" onClick={() => void action("stop")}>■ Stop</button> : <><button className="btn" onClick={() => void action("scan")}>↻ Scan prices</button><button className="btn auction-start" onClick={() => void action("start")}>▶ Sell resources</button></>}</div></div>
      {sale && <div className={`auction-status ${sale.state}`} role="status"><i /> <span>{sale.state === "idle" ? "Ready · scan prices or sell resources" : sale.detail}</span><b>{sale.sold?.length ?? 0} confirmed</b></div>}
      {error && <div className="auction-error" role="alert">{error}</div>}
      <div className="auction-metrics"><div><span>LISTING SLOTS</span><strong>{market?.listings.length ?? "—"}<small> / {market?.slots_max ?? "—"}</small></strong></div><div><span>PLAN · PODS FREED</span><strong>{preview?.total_weight?.toLocaleString() ?? "—"}</strong></div><div><span>PLAN · ASKING PRICE</span><strong>{preview?.total_asking?.toLocaleString() ?? "—"}<small> K</small></strong></div><div><span>PRICES OBSERVED</span><strong>{Object.keys(market?.prices ?? {}).length}</strong></div></div>
      <div className="auction-section-heading"><div><strong>Proposed listings</strong><small>{preview?.state === "partial" ? "Provisional · more prices needed" : "Largest available lots · before fees"}</small></div><span>{preview?.listings.length ?? 0} lots</span></div>
      {groups.length ? <div className="auction-list">{groups.map(lot => { const item = items.get(lot.gid); return <div className="auction-row" key={`${lot.gid}-${lot.quantity}-${lot.price}`}><div className="auction-item-icon">{item?.icon_id != null ? <img src={`/assets/items/${item.icon_id}.png`} alt="" /> : "◇"}</div><div className="auction-item-name"><strong>{lot.name}</strong><small>{lot.count} {lot.count === 1 ? "lot" : "lots"} · ×{lot.quantity} each</small></div><span className="auction-weight">−{lot.weight_freed * lot.count} pods</span><strong className="auction-price">{(lot.price * lot.count).toLocaleString()} <small>K</small></strong></div>; })}</div> : <div className="auction-list-empty">{preview?.reason ?? "No priced lots to display."}</div>}
      {!!preview?.unpriced?.length && <div className="auction-unpriced">{preview.unpriced.length} resources still need prices</div>}
    </>}
  </Panel>;
}
