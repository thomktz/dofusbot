import { useCallback, useEffect, useState } from "react";

type Trade = {
  buy_size: number; sell_size: number; buy_lots: number; sell_lots: number;
  buy_price: number; sell_price: number; cost: number; fees: number;
  units: number; net_profit: number; net_per_unit: number; volume_score: number | null;
};
type Item = {
  gid: number; name: string; icon_id: number | null; captured_at: string | null;
  last_24h: number | null; last_month: number | null; daily_volume: number | null;
  tax_percentage: number; tax_observed: boolean; options: Trade[];
};
type Snapshot = { month_days: number; items: Item[] };
type Feed = { live: Snapshot; replay: Snapshot };

const whole = new Intl.NumberFormat(undefined, { maximumFractionDigits: 0 });
const decimal = new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 });
const money = (value: number | null) => value === null ? "—" : `${whole.format(value)} K`;
const number = (value: number | null) => value === null ? "—" : decimal.format(value);

export function AuctionArbitrage() {
  const [feed, setFeed] = useState<Feed | null>(null);
  const [source, setSource] = useState<keyof Feed | null>(null);
  const [error, setError] = useState("");
  const refresh = useCallback(async (signal?: AbortSignal) => {
    try {
      const response = await fetch("/api/auction/arbitrage", { signal });
      if (!response.ok) throw new Error("Market observations are unavailable.");
      setFeed(await response.json());
      setError("");
    } catch (err) {
      if (!signal?.aborted) setError(err instanceof Error ? err.message : "Market observations are unavailable.");
    }
  }, []);
  useEffect(() => {
    const request = new AbortController();
    void refresh(request.signal);
    const timer = window.setInterval(() => void refresh(request.signal), 7000);
    return () => { request.abort(); window.clearInterval(timer); };
  }, [refresh]);

  const active = source ?? (feed?.live.items.some(item => item.options.length && item.daily_volume !== null) ? "live" : "replay");
  const snapshot = feed?.[active];
  const items = (snapshot?.items ?? []).map(item => ({
    ...item, options: [...item.options].sort((a, b) => (b.volume_score ?? b.net_per_unit) - (a.volume_score ?? a.net_per_unit)),
  })).sort((a, b) => (b.options[0]?.volume_score ?? -Number.MAX_VALUE) - (a.options[0]?.volume_score ?? -Number.MAX_VALUE));

  return <section className="auction-arbitrage" aria-label="Lot arbitrage">
    <div className="auction-hero arbitrage-hero">
      <div><h2>Lot arbitrage</h2><p>Compare buying and selling the same resource in different lot sizes.</p></div>
      <label className="arbitrage-source">Source <select value={active} onChange={event => setSource(event.target.value as keyof Feed)}>
        <option value="live">Session observations</option><option value="replay">Saved packet replay</option>
      </select></label>
    </div>
    <p className="arbitrage-method">Daily volume = (prior 24h + monthly units ÷ {snapshot?.month_days ?? 30}) ÷ 2. Net K/day uses the entire market volume, so it’s a ceiling.</p>
    {error && <p role="alert" className="auction-error">{error}</p>}
    {!feed && !error && <p className="auction-list-empty" role="status">Loading market observations…</p>}
    {feed && !items.length && <p className="auction-list-empty">{active === "live" ? "Select an item in Vente, then open Cours du marché to capture its prices and sales volume." : "No saved auction replay has been imported."}</p>}
    <div className="arbitrage-items">
      {items.map(item => <article className="arbitrage-item" key={`${active}:${item.gid}`}>
        <header className="arbitrage-item-head">
          <div className="auction-item-icon">{item.icon_id !== null ? <img src={`/assets/items/${item.icon_id}.png`} alt="" /> : "◇"}</div>
          <div className="auction-item-name"><strong>{item.name}</strong><small>{item.captured_at ? new Date(item.captured_at).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" }) + " · " : ""}{item.options.length ? `${item.tax_percentage}% ${item.tax_observed ? "tax" : "assumed tax"}` : "No comparable resource lots"}</small></div>
          <dl className="arbitrage-volume">
            <div><dt>Prior 24h</dt><dd>{number(item.last_24h)}</dd></div>
            <div><dt>{snapshot?.month_days ?? 30} days</dt><dd>{number(item.last_month)}</dd></div>
            <div><dt>Units/day</dt><dd>{number(item.daily_volume)}</dd></div>
          </dl>
        </header>
        {item.options.length > 0 && <div className="arbitrage-table-wrap"><table className="arbitrage-table">
          <thead><tr><th scope="col">Trade</th><th scope="col">Buy cost</th><th scope="col">Tax</th><th scope="col">Net / batch</th><th scope="col">Net K/day</th></tr></thead>
          <tbody>{item.options.map(trade => <tr key={`${trade.buy_size}:${trade.sell_size}`}>
            <th scope="row"><strong>{trade.buy_size > trade.sell_size ? "Split" : "Bundle"} <span>×{trade.buy_size} → ×{trade.sell_size}</span></strong><small>Buy {trade.buy_lots} at {money(trade.buy_price)} · Sell {trade.sell_lots} at {money(trade.sell_price)}</small></th>
            <td>{money(trade.cost)}</td><td>{money(trade.fees)}</td>
            <td className={trade.net_profit > 0 ? "arbitrage-positive" : ""}>{money(trade.net_profit)}</td>
            <td className={trade.volume_score !== null && trade.volume_score > 0 ? "arbitrage-positive" : ""}>{money(trade.volume_score)}</td>
          </tr>)}</tbody>
        </table></div>}
      </article>)}
    </div>
  </section>;
}
