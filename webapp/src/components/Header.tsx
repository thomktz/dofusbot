import type { LinkState } from "../link";
import type { NetworkScanStatus } from "../protocol";
import { useNow } from "../useNow";

export function Header({ link, server, network }: { link: LinkState; server: string | null; network: NetworkScanStatus }) {
  const now = useNow(1000);
  let pill: JSX.Element;
  if (link.mock) pill = <span className="pill mock" data-testid="mock-badge" title={link.forced ? "forced by ?mock=1" : `backend ${link.url} unreachable — retrying in background`}>MOCK</span>;
  else if (link.conn === "open") pill = <span className="pill live">● Connected</span>;
  else if (link.conn === "connecting") pill = <span className="pill conn">● connecting…</span>;
  else pill = <span className="pill down">● offline{link.nextRetryMs ? ` · retry ${Math.max(0, Math.ceil((link.nextRetryMs - now) / 1000))}s` : ""}</span>;
  return (
    <div className="hdr">
      <div className="brand"><span className="brand-mark">✦</span><span className="brand-name">Dofus <b>Agent</b></span></div>
      <div className="hdr-conn" data-testid="conn">
        {pill}
        {!link.mock && <span className={`pill ${network.state === "listening" ? "live" : network.state === "error" ? "down" : "conn"}`} title="Passive Dofus protocol listener">{network.state === "listening" ? "● Listening" : `Listener ${network.state}`}</span>}
        <span className="sr-only">{link.mock ? `Mock · ${link.url}` : `${server ?? "—"} · ${link.url}`}</span>
      </div>
    </div>
  );
}
