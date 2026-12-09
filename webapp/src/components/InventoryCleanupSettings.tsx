import { useEffect, useState } from "react";
import type { NetworkScanStatus } from "../protocol";

export function InventoryCleanupSettings({ cleanup, connected, onSave, onRun, onDump }: {
  cleanup: NetworkScanStatus["inventory_cleanup"]; connected: boolean;
  onSave: (selected: number[], enabled: boolean, interval: number) => Promise<boolean>;
  onRun: () => Promise<boolean>;
  onDump: () => Promise<boolean>;
}) {
  const [selected, setSelected] = useState<number[]>([]);
  const [query, setQuery] = useState("");
  const [enabled, setEnabled] = useState(false);
  const [interval, setIntervalMinutes] = useState(30);
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState("");
  useEffect(() => { setSelected(cleanup?.selected ?? []); setEnabled(cleanup?.enabled ?? false); setIntervalMinutes(cleanup?.interval_minutes ?? 30); setNotice(""); }, [cleanup?.character_id]);
  const items = (cleanup?.items ?? []).filter(item => (item.name ?? `Item ${item.gid}`).toLocaleLowerCase().includes(query.toLocaleLowerCase()));
  return <>
    <h3>Inventory cleanup</h3>
    <p className="dim small">Choose items this character should discard. This list includes items seen in earlier inventory snapshots.</p>
    <label className="cleanup-item"><input type="checkbox" checked={enabled} onChange={event => setEnabled(event.target.checked)} />Repeat cleanup automatically</label>
    <label>Check every <input aria-label="Cleanup interval in minutes" type="number" min={1} max={1440} value={interval} onChange={event => setIntervalMinutes(Number(event.target.value))} /> minutes</label>
    <p className="dim small">Clean now works once even when repeating is off. Cleanup waits for combat, dialogue, workshops and the current agent action to finish, then handles one stack at a time. The agent can continue between confirmed deletions.</p>
    <p className="dim small">If the item or confirmation cannot be verified, cleanup stops and reports the reason. This screen-based sequence has not yet been tested live.</p>
    {cleanup?.status && <p className="small"><strong>Status:</strong> {cleanup.status}{cleanup.enabled && cleanup.next_in_seconds != null && cleanup.next_in_seconds > 0 ? ` · next check in about ${Math.ceil(cleanup.next_in_seconds / 60)} min` : ""}</p>}
    <input aria-label="Search cleanup items" placeholder="Search items and resources" value={query} onChange={event => setQuery(event.target.value)} />
    <div className="cleanup-items">
      {items.map(item => <label className="cleanup-item" key={item.gid}>
        <input type="checkbox" checked={selected.includes(item.gid)} onChange={event => setSelected(current => event.target.checked ? [...current, item.gid] : current.filter(id => id !== item.gid))} />
        {item.icon_id != null && <img src={`/assets/items/${item.icon_id}.png`} alt="" />}
        <span>{item.name ?? `Item ${item.gid}`}</span><small>{item.quantity ? `×${item.quantity}` : "not held"}</small>
      </label>)}
      {!items.length && <span className="dim small">{cleanup?.character_id == null ? "Connect a character and listen to inventory data." : "No matching observed items."}</span>}
    </div>
    <button className="btn small" disabled={!connected || cleanup?.character_id == null || saving} onClick={async () => {
      setSaving(true); const ok = await onSave(selected, enabled, interval); setSaving(false); setNotice(ok ? "Cleanup settings saved." : "Could not save cleanup settings.");
    }}>{saving ? "Saving…" : `Save settings (${selected.length} items)`}</button>
    <button className="btn small" disabled={!connected || cleanup?.character_id == null || saving || selected.length === 0} onClick={async () => {
      setSaving(true); const saved = await onSave(selected, enabled, interval); const ok = saved && await onRun(); setSaving(false); setNotice(ok ? "Cleanup requested; waiting for a safe moment." : "Could not start cleanup.");
    }}>Clean now</button> {notice && <span className="small">{notice}</span>}
    <button className="btn small" disabled={!connected || saving} onClick={async () => {
      setSaving(true); setNotice("Hover the item in Dofus now; capturing in 5 seconds…"); const ok = await onDump(); setSaving(false); setNotice(ok ? "Inventory OCR debug dump saved." : "Could not capture inventory OCR.");
    }}>Save inventory OCR debug (5s)</button>
  </>;
}
