import { useEffect, useState } from "react";

export function GameWindowPreview({ profileId, scene }: { profileId?: string | null; scene: number | null }) {
  const [request, setRequest] = useState({ scene, revision: 0 });
  const captureScene = request.scene;
  const [snapshot, setSnapshot] = useState<{ url?: string; error?: string; revision: number }>();
  useEffect(() => {
    const controller = new AbortController();
    let url: string | undefined;
    const query = profileId ? new URLSearchParams({ profile_id: profileId }).toString() : "";
    void (async () => {
      try {
        const response = await fetch(`/api/world/window-preview?${query}`, { signal: controller.signal, cache: "no-store" });
        if (!response.ok || !response.headers.get("content-type")?.startsWith("image/")) {
          const error = await response.json().catch(() => null);
          throw new Error(typeof error?.detail === "string" ? error.detail : "Game preview unavailable.");
        }
        const blob = await response.blob();
        if (controller.signal.aborted) return;
        url = URL.createObjectURL(blob);
        setSnapshot({ url, revision: request.revision });
      } catch (error) {
        if (!controller.signal.aborted) setSnapshot({ error: error instanceof Error ? error.message : "Game preview unavailable.", revision: request.revision });
      }
    })();
    return () => {
      controller.abort();
      if (url) URL.revokeObjectURL(url);
    };
  }, [profileId, request]);

  const loading = snapshot?.revision !== request.revision;
  const moved = scene !== captureScene;
  return <div className="game-window-preview">
    {!loading && !moved && snapshot.url
      ? <img src={snapshot.url} alt="Current Dofus game window" />
      : <div className="empty" role="status">{moved ? "Map changed. Refresh to see the new scene." : loading ? "Capturing game window…" : snapshot.error}</div>}
    <div className="world-map-footer">
      <small>Game snapshot</small>
      <button className="btn small" disabled={loading && !moved} onClick={() => setRequest(value => ({ scene, revision: value.revision + 1 }))}>Refresh view</button>
    </div>
  </div>;
}
