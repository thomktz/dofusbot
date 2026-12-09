import { useEffect, useMemo, useRef, useState } from "react";

import { GuideSteps, type GuideDetail, type GuideProgress } from "./GuideSteps";

type CatalogGuide = {
  id: number; name: string; title: string; description: string; kind: string; language?: string;
  steps?: number; downloads: number; tags: string[]; search?: string[];
  regions?: string[]; successes?: string[]; progress?: GuideProgress;
};
type IndexStatus = { running: boolean; cancelled: boolean; total: number; indexed: number; failed: number; current?: string };
type Catalog = { guides: CatalogGuide[]; character?: string; live: boolean; warning?: string; active_guide?: number; goal_state?: string; map_id?: number; indexing?: IndexStatus };
const endpoint = "/api/agent/guide-library";
const normalize = (value: string) => value.normalize("NFKD").replace(/\p{M}/gu, "").toLowerCase()
  .replace(/œ/g, "oe").replace(/æ/g, "ae").replace(/[^\p{L}\p{N}]+/gu, " ").trim();

async function request<T>(url: string, signal?: AbortSignal, method?: string, body?: unknown): Promise<T> {
  const response = await fetch(url, { signal, method, ...(body ? {
    body: JSON.stringify(body), headers: { "content-type": "application/json" },
  } : {}) });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(typeof body?.detail === "string" ? body.detail : `HTTP ${response.status}`);
  }
  return response.json();
}

function progressLabel(progress?: GuideProgress) {
  if (!progress) return "Open to index";
  if (!progress.total) return "No tracked quests";
  if (progress.percent === null) return "Progress unavailable";
  return `${progress.percent}%`;
}

export function GuideLibrary({ onStarted, initialGuide }: { onStarted: () => void; initialGuide?: number }) {
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [catalogError, setCatalogError] = useState("");
  const [detail, setDetail] = useState<GuideDetail | null>(null);
  const [detailError, setDetailError] = useState("");
  const [query, setQuery] = useState("");
  const [language, setLanguage] = useState("all");
  const [status, setStatus] = useState("all");
  const [selected, setSelected] = useState<number | null>(initialGuide ?? null);
  const [detailView, setDetailView] = useState<"steps" | "quests" | "info">("steps");
  const [jumpTo, setJumpTo] = useState<number>();
  const [stepViewKey, setStepViewKey] = useState(0);
  const [limit, setLimit] = useState(60);
  const [starting, setStarting] = useState(false);
  const [reload, setReload] = useState(0);
  const warm = useRef(false);
  const selectedSummary = catalog?.guides.find(guide => guide.id === selected);
  const completedCount = selectedSummary?.progress?.completed;
  const character = catalog?.character;
  const mapId = catalog?.map_id;

  useEffect(() => {
    const controller = new AbortController();
    let pending = false;
    const refresh = async () => {
      if (pending) return;
      pending = true;
      try {
        const data = await request<Catalog>(endpoint, controller.signal);
        if (!controller.signal.aborted) {
          setCatalog(data);
          setSelected(current => current ?? data.active_guide ?? data.guides.find(guide => guide.id === 2)?.id ?? data.guides[0]?.id ?? null);
          setCatalogError("");
          if (!warm.current) {
            warm.current = true;
            const primary = [2, 2747].filter(id => data.guides.some(guide => guide.id === id && !guide.progress));
            for (const id of primary) {
              await request(`${endpoint}/${id}`, controller.signal).catch(() => undefined);
            }
            if (primary.length && !controller.signal.aborted) setReload(value => value + 1);
          }
        }
      } catch (error) {
        if (!controller.signal.aborted) setCatalogError(String(error instanceof Error ? error.message : error));
      } finally {
        pending = false;
      }
    };
    void refresh();
    const timer = window.setInterval(refresh, 3000);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, [reload]);

  useEffect(() => {
    const controller = new AbortController();
    if (selected === null) return;
    request<GuideDetail>(`${endpoint}/${selected}`, controller.signal).then(result => {
      if (!controller.signal.aborted) {
        setDetail(result);
        if (completedCount === undefined) setReload(value => value + 1);
      }
    }).catch(error => {
      if (!controller.signal.aborted) setDetailError(String(error instanceof Error ? error.message : error));
    });
    return () => controller.abort();
  }, [selected, character, completedCount, mapId]);

  const languages = useMemo(() => [...new Set((catalog?.guides ?? []).flatMap(guide => guide.language ? [guide.language] : []))].sort(), [catalog]);
  const matches = useMemo(() => {
    const q = normalize(query);
    const words = q.split(" ").filter(Boolean);
    return (catalog?.guides ?? []).flatMap(guide => {
      if (language !== "all" && guide.language !== language) return [];
      if (status === "underway" && !(guide.progress?.active.length || (guide.progress?.completed && guide.progress.completed < guide.progress.total))) return [];
      if (status === "complete" && guide.progress?.percent !== 100) return [];
      const title = normalize(`${guide.name} ${guide.title}`);
      const metadata = normalize([guide.description, ...guide.tags, ...(guide.search ?? [])].join(" "));
      if (!words.every(word => title.includes(word) || metadata.includes(word))) return [];
      const score = q ? (title.includes(q) ? 100 : 0) + words.filter(word => title.includes(word)).length * 5 : 0;
      return [{ guide, score }];
    }).sort((a, b) => b.score - a.score).map(row => row.guide);
  }, [catalog, language, query, status]);

  const selectedDetail = detail?.id === selected ? detail : null;
  const progress = selectedSummary?.progress ?? selectedDetail?.progress;
  const running = catalog?.goal_state === "running" || catalog?.goal_state === "waiting_confirmation";
  const current = catalog?.active_guide === selected;
  const canStart = Boolean(selectedDetail && progress && progress.percent !== null && progress.percent < 100
    && (!running || current));
  const indexing = catalog?.indexing;
  const unindexed = matches.filter(guide => !guide.progress);
  const select = (id: number, step?: number) => {
    setSelected(id); setJumpTo(step); setStepViewKey(key => key + 1); setDetailView("steps"); setDetailError("");
  };

  async function indexGuides(stop = false) {
    try {
      await request(`${endpoint}/index`, undefined, stop ? "DELETE" : "POST", stop ? undefined : {
        ids: unindexed.map(guide => guide.id),
      });
      setReload(value => value + 1);
    } catch (error) {
      setCatalogError(String(error instanceof Error ? error.message : error));
    }
  }

  async function start() {
    if (!selectedDetail || !canStart || starting) return;
    if (current && running) { onStarted(); return; }
    setStarting(true);
    setDetailError("");
    try {
      await request(`${endpoint}/${selectedDetail.id}/start`, undefined, "POST");
      onStarted();
    } catch (error) {
      setDetailError(String(error instanceof Error ? error.message : error));
    } finally {
      setStarting(false);
    }
  }

  return <section className="quest-workbench" aria-label="Quest guide library">
    <header className="quest-workbench-heading">
      <div className="quest-workbench-title"><span className="quest-book-mark" aria-hidden="true">▤</span><div><h2>Quest guides</h2><p>{catalog?.character ? `${catalog.character} · ${catalog.live ? "Live journal" : "Last observed journal"}` : "Ganymède library"}</p></div></div>
      {catalog && <span className="quest-workbench-catalog-label">{catalog.guides.length} guides</span>}
    </header>
    <div className="guide-library-controls">
      <input type="search" aria-label="Search guides" placeholder="Search guides, quests, successes, regions, NPCs…" value={query} onChange={event => { setQuery(event.target.value); setLimit(60); }} />
      <select aria-label="Language" value={language} onChange={event => { setLanguage(event.target.value); setLimit(60); }}>
        <option value="all">All languages</option>
        {languages.map(lang => <option key={lang} value={lang}>{({ en: "English", fr: "French", es: "Spanish", pt: "Portuguese" } as Record<string, string>)[lang] ?? lang}</option>)}
      </select>
      <select aria-label="Guide progress" value={status} onChange={event => { setStatus(event.target.value); setLimit(60); }}>
        <option value="all">All progress</option><option value="underway">In progress</option><option value="complete">Completed</option>
      </select>
    </div>
    {catalogError && <p role="alert" className="bad">{catalogError} <button className="btn small" onClick={() => setReload(value => value + 1)}>Retry</button></p>}
    {catalog?.warning && <p className="dim small">Showing the saved catalog. Ganymède is currently unavailable.</p>}
    {!catalog && !catalogError && <p role="status">Loading guides…</p>}
    {catalog && <div className="guide-library-count dim small">
      <span>{matches.length === catalog.guides.length ? "All guides" : `${matches.length} matching guides`}</span>
      {indexing?.running ? <div className="guide-library-index">
        <span>{indexing.indexed + indexing.failed} / {indexing.total} indexed or checked · {indexing.cancelled ? "Stopping…" : indexing.current ?? "Queued"}</span>
        <button className="btn small" disabled={indexing.cancelled} onClick={() => void indexGuides(true)}>Stop indexing</button>
      </div> : unindexed.length > 0 && <button className="btn small" onClick={() => void indexGuides()}>Index {unindexed.length} {query ? "matching" : "listed"} guides</button>}
      {!indexing?.running && Boolean(indexing?.failed) && <span>{indexing?.failed} guides could not be indexed</span>}
    </div>}
    {catalog && <div className="guide-library-grid">
      <nav className="guide-library-list" aria-label="Available guides">
        {matches.slice(0, limit).map(guide => <button key={guide.id} className={`guide-quest guide-library-row ${selected === guide.id ? "selected" : ""}`} onClick={() => select(guide.id)} aria-pressed={selected === guide.id}>
          <div><strong>{guide.name}</strong><small>{[guide.kind === "gp" ? "Main guide" : null, guide.language?.toUpperCase(), guide.regions?.slice(0, 2).join(" · ") || (guide.steps ? `${guide.steps} guide steps` : null)].filter(Boolean).join(" · ")}</small></div>
          <span className={`guide-progress-label ${guide.progress?.percent === 100 ? "complete" : ""}`}>{progressLabel(guide.progress)}</span>
        </button>)}
        {!matches.length && <p className="dim">No guides match your search.</p>}
        {matches.length > limit && <button className="btn small" onClick={() => setLimit(limit + 60)}>Show more guides</button>}
      </nav>
      <article className="guide-library-detail" aria-live="polite">
        {selected === null && <p className="dim">Choose a guide to see its quests, progress and starting point.</p>}
        {selected !== null && !selectedDetail && !detailError && <p role="status">Indexing {selectedSummary?.name ?? "guide"}…</p>}
        {detailError && <p className="bad" role="alert">{detailError}</p>}
        {selectedDetail && <>
          <div className="guide-detail-hero">
            <div className="guide-detail-meta"><span>{selectedSummary?.kind === "gp" ? "Ganymède · Main guide" : "Ganymède guide"}</span><a href={selectedDetail.url} target="_blank" rel="noreferrer">Source ↗</a></div>
            <div className="guide-detail-title"><h3>{selectedDetail.name}</h3>
              <button className="btn guide-resume" disabled={!canStart || starting} onClick={() => void start()}>
                {starting ? "Opening…" : current && running ? "Open active goal" : current || progress?.completed || progress?.active.length ? "Resume guide" : "Start guide"}
              </button>
            </div>
            {selectedDetail.regions.length > 0 && <p className="guide-hero-regions">{selectedDetail.regions.slice(0, 5).join(" · ")}</p>}
            {progress && <div className="guide-progress-box">
              <strong>{progressLabel(progress)}</strong><span>{progress.completed} / {progress.total} quests confirmed</span>
              {progress.percent !== null && <progress aria-label="Verified quest completion" value={progress.percent} max={100} />}
            </div>}
            {running && !current && <small className="dim">Pause the current goal to switch guides.</small>}
          </div>
          <div className="guide-view-tabs" aria-label="Guide detail views">
            {(["steps", "quests", "info"] as const).map(view => <button key={view} aria-pressed={detailView === view} onClick={() => setDetailView(view)}>
              {view === "steps" ? `Walkthrough · ${selectedDetail.steps.length}` : view === "quests" ? `Quests · ${selectedDetail.quests.length}` : "Guide info"}
            </button>)}
          </div>
          {detailView === "steps" && progress && <GuideSteps key={stepViewKey} guide={selectedDetail} progress={progress} jumpTo={jumpTo} onLinked={select} />}
          {detailView === "quests" && <ol className="guide-quest-status">
            {selectedDetail.quests.map(quest => {
              const stage = progress?.completed_ids.includes(quest.id) ? "Done" : progress?.active.includes(quest.id) ? "Active" : progress?.percent !== null && progress ? "Upcoming" : "Unknown";
              const label = progress?.activated_only_ids?.includes(quest.id) ? "Started" : stage;
              const first = selectedDetail.steps.find(step => step.lines.some(line => line.quest_id === quest.id && line.phase !== "setup"));
              return <li key={quest.id}><button className="guide-inline-link" disabled={!first} onClick={() => select(selectedDetail.id, first?.number)}>{quest.name}</button><small data-state={stage}>{label}</small></li>;
            })}
          </ol>}
          {detailView === "info" && <div className="guide-detail-info">
            {selectedDetail.id === 2747 && <p>GP0 links the main guides into a level 1–200 route. Open a linked guide to track its own quests.</p>}
            {selectedDetail.next_quest?.name && <p><strong>Next quest</strong> · {selectedDetail.next_quest.name}</p>}
            {selectedDetail.successes.length > 0 && <details open><summary>Related successes ({selectedDetail.successes.length})</summary><p>{selectedDetail.successes.join(" · ")}</p></details>}
            {selectedDetail.linked_guides.length > 0 && <details><summary>Linked guides ({selectedDetail.linked_guides.length})</summary><div className="guide-linked">
              {selectedDetail.linked_guides.map(id => <button key={id} className="btn small" onClick={() => select(id)}>{catalog?.guides.find(guide => guide.id === id)?.name ?? `Guide ${id}`}</button>)}
            </div></details>}
            {selectedDetail.unmapped.length > 0 && <details><summary>Quests without a verified match ({selectedDetail.unmapped.length})</summary><p>{selectedDetail.unmapped.join(" · ")}</p></details>}
          </div>}
        </>}
      </article>
    </div>}
  </section>;
}
