import { useCallback, useEffect, useMemo, useReducer, useState } from "react";
import { Link } from "./link";
import { MockBackend } from "./mock/mockBackend";
import { parseParams } from "./params";
import type { ClientPayloads, ClientType } from "./protocol";
import { initialState, reducer } from "./store";
import { Header } from "./components/Header";
import { isActiveFight, NetworkScanPanel } from "./components/CombatPanel";
import { FightReplay } from "./components/FightReplay";
import { WorldMapPanel } from "./components/WorldMapPanel";
import { MapAtlasPanel } from "./components/MapAtlasPanel";
import { ZoneBonusesPanel } from "./components/ZoneBonusesPanel";
import { CraftPlanPanel } from "./components/CraftPlanPanel";
import { FightPolicyPicker, FightStatusPanel } from "./components/FightStatusPanel";
import { Toasts } from "./components/Toasts";
import { DashboardOverview } from "./components/DashboardOverview";
import { AdventurePanel } from "./components/AdventurePanel";
import { AuctionPanel } from "./components/AuctionPanel";
import { AgentGoalPanel } from "./components/AgentGoalPanel";
import { ProfessionPlanner } from "./components/ProfessionPlanner";
import { MetiersPanel } from "./components/MetiersPanel";
import { AgentActivityPanel } from "./components/AgentActivityPanel";
import { GuideLibrary } from "./components/GuideLibrary";
import { guideIdForRun } from "./components/GuideRunSteps";
import { InventoryCleanupSettings } from "./components/InventoryCleanupSettings";
import { MissionBar } from "./components/MissionBar";
import { TodoPanel } from "./components/TodoPanel";
import { goalAtlasDestination } from "./atlasDestination";

const params = parseParams(window.location.search);

export function App() {
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [profilesOpen, setProfilesOpen] = useState(false);
  const [quittingProfile, setQuittingProfile] = useState<string | null>(null);
  const [createProfileOpen, setCreateProfileOpen] = useState(false);
  const [profileCreateError, setProfileCreateError] = useState<string | null>(null);
  const [selectedAccount, setSelectedAccount] = useState<number | null>(null);
  const [workspace, setWorkspace] = useState<"world" | "map" | "combat" | "auction" | "agent" | "quests" | "metiers" | "todo">("world");
  const [agentToolsOpen, setAgentToolsOpen] = useState(false);
  const [profileLabel, setProfileLabel] = useState("");
  const [newProfileEmail, setNewProfileEmail] = useState("");
  const [newProfilePassword, setNewProfilePassword] = useState("");
  const [editingProfile, setEditingProfile] = useState<string | null>(null);
  const [editedLabel, setEditedLabel] = useState("");
  const [credentialsProfile, setCredentialsProfile] = useState<string | null>(null);
  const [credentialEmail, setCredentialEmail] = useState("");
  const [credentialPassword, setCredentialPassword] = useState("");
  const [goalProfile, setGoalProfile] = useState<string | null>(null);
  const [profileGoalText, setProfileGoalText] = useState("");
  const [calibrationAction, setCalibrationAction] = useState<"start" | "stop" | "fit" | "overlay" | "adopt" | null>(null);
  const [calibrationNotice, setCalibrationNotice] = useState<string | null>(null);
  const [dialogPreviewNonce, setDialogPreviewNonce] = useState(0);
  // The backend owns the geometry-keyed saved area.  This is the one and only
  // rectangle drawn in Settings; no browser-local geometry survives a reload.
  const [dialogAreaPoints, setDialogAreaPoints] = useState<{ x: number; y: number }[]>([]);
  const [dialogDrawing, setDialogDrawing] = useState(false);
  const link = useMemo(() => new Link({ url: params.wsUrl, forceMock: params.forceMock, createMock: () => new MockBackend() }), []);
  const [st, dispatch] = useReducer(reducer, link.state, initialState);
  useEffect(() => {
    const offS = link.onState((s) => dispatch({ t: "link", s }));
    const offM = link.onMessage((m) => dispatch({ t: "msg", m }));
    link.start();
    return () => { offS(); offM(); link.stop(); };
  }, [link]);
  const connected = st.link.conn === "open";
  useEffect(() => {
    const area = st.dialogOcr.saved_area;
    if (!area) {
      setDialogAreaPoints([]);
      return;
    }
    if (!dialogDrawing) setDialogAreaPoints(area.points);
  }, [st.dialogOcr.saved_area, dialogDrawing]);
  const dialogPreviewUrl = useMemo(() => {
    const u = new URL(params.wsUrl);
    u.protocol = u.protocol === "wss:" ? "https:" : "http:";
    u.pathname = "/api/dialog-ocr/preview";
    u.search = `t=${dialogPreviewNonce}`;
    return u.toString();
  }, [dialogPreviewNonce]);
  const movementSamples = Array.isArray(st.calibration?.samples) ? st.calibration.samples : [];
  const activeAccount = selectedAccount ?? st.accounts.active_account_id;
  const activeProfile = st.accounts.profiles?.find(profile => profile.id === st.accounts.active_profile_id);
  const activeClient = st.accounts.clients?.find(client => client.profile_id === activeProfile?.id);
  const request = useCallback(<K extends ClientType>(type: K, payload: ClientPayloads[K]) =>
    link.send(type, payload).then((r) => {
      if (!r.ok) dispatch({ t: "toast", kind: "error", text: `${type} failed: ${r.error ?? "unknown error"}` });
      return r.ok;
    }), [link]);
  const quitDofus = async (profileId: string, label: string) => {
    if (quittingProfile !== null) return;
    setQuittingProfile(profileId);
    try {
      if (await request("dofus.close", { profile_id: profileId })) {
        dispatch({ t: "toast", kind: "info", text: `Dofus closed for ${label}.` });
      }
    } finally {
      setQuittingProfile(null);
    }
  };
  const createProfile = async () => {
    const label = profileLabel.trim();
    if (!label) return;
    if (!newProfileEmail.trim() || !newProfilePassword) {
      setProfileCreateError("Enter the Ankama email and password so this profile can continue directly to authentication.");
      return;
    }
    setProfileCreateError(null);
    if (!await request("accounts.profile.onboard", { label, email: newProfileEmail.trim(), password: newProfilePassword })) return;
    setProfileLabel("");
    setNewProfileEmail("");
    setNewProfilePassword("");
    setCreateProfileOpen(false);
    setProfilesOpen(true);
  };
  const attackGroup = useCallback((entityId: number | null) => {
    if (entityId == null) {
      dispatch({ t: "toast", kind: "error", text: "This mob group has no live protocol identity." });
      return;
    }
    void request("npcs.attack", { entity_id: entityId, auto: false });
  }, [request]);
  const runCalibrationAction = (action: NonNullable<typeof calibrationAction>, pending: string, success: string, invoke: () => Promise<boolean>) => {
    setCalibrationAction(action);
    setCalibrationNotice(pending);
    void invoke().then(ok => setCalibrationNotice(ok ? success : "That request was rejected; the reason is shown below.")).finally(() => setCalibrationAction(null));
  };
  return (
    <main className="pane network-only app-shell">
      <header className="app-chrome">
        <div className="app-header-row">
          <Header link={st.link} server={st.hello?.server ?? null} network={st.network} />
          <div className="app-header-actions">
            <button className="btn" disabled={!connected || activeClient?.state !== "launched" || quittingProfile !== null}
              title={activeProfile ? `Quit Dofus for ${activeProfile.label}` : "Select a running Dofus profile"}
              onClick={() => { if (activeProfile) void quitDofus(activeProfile.id, activeProfile.label); }}>
              {quittingProfile !== null && quittingProfile === activeProfile?.id ? "Quitting…" : "Quit Dofus"}
            </button>
            <button className="btn account-button" onClick={() => { setProfilesOpen(true); void request("accounts.refresh", {}); }}>Profiles</button>
            <button className="btn settings-button" aria-label="Settings" title="Settings" onClick={() => setSettingsOpen(true)}>⚙</button>
          </div>
        </div>
        {(st.accounts.profiles?.length ?? 0) > 0 ? <nav className="account-tabs" aria-label="Dofus account profiles">{st.accounts.profiles!.map(profile => { const client = st.accounts.clients?.find(item => item.profile_id === profile.id); const live = st.accounts.accounts.find(account => account.profile_id === profile.id); const active = st.accounts.active_profile_id === profile.id; return <button key={profile.id} className={`account-tab ${active ? "active" : ""}`} onClick={() => void request("accounts.profile.open", { profile_id: profile.id })}>{profile.label}<small>{client?.state === "launched" ? (live?.character.level != null ? ` · Lv ${live.character.level}` : " · live") : client?.state === "launching" ? " · launching" : " · open"}</small></button>; })}</nav> : st.accounts.accounts.length > 0 && <nav className="account-tabs" aria-label="Live game sessions">{st.accounts.accounts.map(account => <button key={account.account_id} className={`account-tab ${activeAccount === account.account_id ? "active" : ""}`} onClick={() => { setSelectedAccount(account.account_id); void request("accounts.select", { account_id: account.account_id }); }}>{account.character.name || `Account ${account.account_id}`}<small>{account.character.level != null ? ` · Lv ${account.character.level}` : " · connecting"}</small></button>)}</nav>}
        <DashboardOverview game={st.game} result={st.network.result} />
        <MissionBar status={st.agentGoal} onOpen={() => setWorkspace("agent")} onPause={() => void request("agent.goal.pause", {})} onResume={() => void request("agent.goal.resume", {})} />
      </header>
      <div className="app-body"><nav className="workspace-nav" aria-label="Dashboard sections"><button className={workspace === "world" ? "active" : ""} onClick={() => setWorkspace("world")}><span>◇</span>World</button><button className={workspace === "map" ? "active" : ""} onClick={() => setWorkspace("map")}><span>⌖</span>Map</button><button className={workspace === "combat" ? "active" : ""} onClick={() => setWorkspace("combat")}><span>⚔</span>Combat</button><button className={workspace === "auction" ? "active" : ""} onClick={() => setWorkspace("auction")}><span>⚖</span>Auction</button><button className={workspace === "quests" ? "active" : ""} onClick={() => setWorkspace("quests")}><span>▤</span>Quests</button><button className={workspace === "agent" ? "active" : ""} onClick={() => setWorkspace("agent")}><span>✦<i className={`agent-nav-dot ${st.agentGoal.llm_active ? "on" : ""}`} /></span>Agent</button><button className={workspace === "metiers" ? "active" : ""} onClick={() => setWorkspace("metiers")}><span aria-hidden="true">⚒</span>Métiers</button><button className={workspace === "todo" ? "active" : ""} onClick={() => setWorkspace("todo")}><span aria-hidden="true">☑</span>Todo</button><div className="workspace-nav-foot"><i className={`dot ${st.network.state === "listening" ? "on" : ""}`} />{st.network.state === "listening" ? "Live" : "Offline"}</div></nav><section className="workspace">
        {workspace === "agent" && <><AgentGoalPanel status={st.agentGoal} questProgress={st.questProgress} mapId={st.network.result?.map_id} connected={connected}
          onStart={(goal, on_complete) => void request("agent.goal.start", { goal, on_complete })}
          onStartWorkflow={(title, steps, bank) => request("agent.workflow.start", { title, steps, ...bank })}
          onSend={(text) => void request("agent.chat.send", { text })}
          onChallengeBonus={(bonus) => void request("agent.challenge_bonus.set", { bonus })}
          onFarmingLimits={(limits) => void request("agent.farming_limits.set", limits).then(ok => { if (ok) dispatch({ t: "toast", kind: "info", text: "Farming limits saved" }); })}
          onPause={() => void request("agent.goal.pause", {})}
          onResume={() => void request("agent.goal.resume", {})}
          onReset={() => void request("agent.goal.reset", {})}
          onQuestPlan={() => setWorkspace("quests")} />
        <details className="agent-tools" open={agentToolsOpen} onToggle={event => setAgentToolsOpen(event.currentTarget.open)}>
          <summary>Profession tools and diagnostics</summary>
          {agentToolsOpen && <><ProfessionPlanner key={`${st.accounts.active_profile_id ?? "none"}:${activeAccount ?? "none"}`}
          jobs={st.network.result?.jobs ?? []} region={st.network.result?.map_position?.area_name}
          connected={connected} canStart={connected && !st.agentGoal.active && st.network.state === "listening"}
          active={st.agentGoal.run?.job_spec?.profession_goal}
          currentStep={st.agentGoal.run?.job_spec?.workflow?.current_index}
          onStart={plan => request("agent.professions.start", plan)} />
        <CraftPlanPanel key={`${st.accounts.active_profile_id ?? "none"}:${st.accounts.active_account_id ?? "none"}`} revision={JSON.stringify({ items: st.network.result?.inventory?.objects?.map(item => [item.gid, item.quantity, item.position]), quests: st.network.result?.quests?.active })} /><AgentActivityPanel logs={st.logs} /></>}
        </details></>}
        {workspace === "metiers" && <MetiersPanel key={`${st.accounts.active_profile_id ?? activeAccount ?? "none"}:${st.network.result?.character?.entity_id ?? "none"}`}
          liveJobs={st.network.result?.jobs ?? []} characterId={st.network.result?.character?.entity_id} goalStatus={st.agentGoal} />}
        {workspace === "quests" && <GuideLibrary key={`${st.accounts.active_profile_id ?? activeAccount ?? "none"}`} initialGuide={guideIdForRun(st.agentGoal.run)} onStarted={() => setWorkspace("agent")} />}
        {(workspace === "world" || workspace === "map") && <WorldMapPanel result={st.network.result} profileId={st.accounts.active_profile_id} onMove={(direction) => void request("map.move", { direction })} onCell={(cell) => void request("map.go_to_cell", { cell })} onMob={attackGroup} onNpc={(entity_id, cell) => void request("npcs.talk", { entity_id, cell })} onInteractive={(id, cell) => void request("interactives.use", { id, cell })} />}
        {workspace === "map" && <ZoneBonusesPanel profileId={st.accounts.active_profile_id} />}
        {workspace === "map" && <MapAtlasPanel currentMap={st.network.result?.map_id} destination={goalAtlasDestination(st.agentGoal)} region={st.network.result?.map_position?.subarea_name ?? st.network.result?.map_position?.area_name} />}
        {workspace === "world" && <NetworkScanPanel network={st.network} connected={connected} npcs={st.npcs} onAttackGroup={attackGroup}
          onTalkNpc={(entityId, cell) => { if (cell != null) void request("npcs.talk", { entity_id: entityId, cell }); }}
          onUseInteractive={(id, cell) => { if (cell != null) void request("interactives.use", { id, cell }); }}
          onStart={() => void request("network.scan.start", {})}
          onStop={() => void request("network.scan.stop", {})}
          onSemiAutoFight={() => void request("fight.semi_auto", {})} />}
        {workspace === "combat" && <><FightPolicyPicker autoFight={st.network.auto_fight} inFight={isActiveFight(st.network.result)} /><FightStatusPanel result={st.network.result} autoFight={st.network.auto_fight} onAutoFight={() => void request("fight.start", { auto: true })} onStopAutoFight={() => void request("fight.auto.stop", {})} />{isActiveFight(st.network.result) ? <FightReplay result={st.network.result} /> : <div className="workspace-empty">Combat data appears here when a live fight begins.</div>}</>}
        {workspace === "auction" && <AuctionPanel result={st.network.result} live={st.network.state === "listening"} />}
        {workspace === "todo" && <TodoPanel />}
      </section></div>
      <AdventurePanel result={st.network.result} dialogOcr={st.dialogOcr} onReply={(replyId) => void request("dialog.reply", { reply_id: replyId })} onDumpOcr={() => void request("dialog.ocr.dump", {}).then(ok => { if (ok) dispatch({ t: "toast", kind: "info", text: "OCR screenshot, overlay and transcript saved in captures/debug." }); })} onLeave={() => void request("dialog.leave", {})} onUseItem={(uid) => void request("inventory.use", { object_uid: uid })} onQuestNext={() => void request("quest.next", {})} />
      <Toasts toasts={st.toasts} dismiss={(id) => dispatch({ t: "dismiss", id })} />
      {profilesOpen && <div className="modal-backdrop" onClick={() => setProfilesOpen(false)}><section className="settings-modal profiles-modal" onClick={e => e.stopPropagation()}>
        <div className="settings-head"><div><h2>Profiles</h2><p className="dim small">Each profile is an independent Dofus account and game session.</p></div><button className="btn small" onClick={() => setProfilesOpen(false)}>Close</button></div>
        <p className="dim small">Every profile is independent—there is no main account. Credentials are stored only in your macOS Keychain; the password is never shown again or sent to the dashboard after saving. Authenticate opens Ankama in Chrome with its fields prefilled; you still complete any MFA or Shield prompt yourself.</p>
        <div className="profile-list-head"><h3>Your profiles</h3><button className="btn" disabled={!connected} onClick={() => { setProfileCreateError(null); setProfileLabel(""); setNewProfileEmail(""); setNewProfilePassword(""); setCreateProfileOpen(true); }}>+ Create profile</button></div>
        {(st.accounts.profiles ?? []).map(profile => { const client = st.accounts.clients?.find(item => item.profile_id === profile.id); const live = st.accounts.accounts.find(account => account.profile_id === profile.id); const editing = editingProfile === profile.id; const editingCredentials = credentialsProfile === profile.id; const editingGoal = goalProfile === profile.id; const slot = st.accounts.window_slots?.[profile.id]; const authText = profile.authentication === "ready" ? `authenticated${profile.authenticated_at ? ` · ${new Date(profile.authenticated_at * 1000).toLocaleString()}` : ""}` : "not authenticated"; return <div className="connection-settings" key={profile.id}><div>{editing ? <div className="row gap"><input aria-label={`Rename ${profile.label}`} value={editedLabel} onChange={e => setEditedLabel(e.target.value)} /><button className="btn small" disabled={!editedLabel.trim()} onClick={() => { void request("accounts.profile.rename", { profile_id: profile.id, label: editedLabel.trim() }); setEditingProfile(null); }}>Save</button><button className="btn small" onClick={() => setEditingProfile(null)}>Cancel</button></div> : <><strong>{profile.label}</strong><span className="dim small"> · {authText} · {profile.credentials_saved ? "credentials saved" : "no saved credentials"}{client ? ` · client ${client.state}` : ""}{slot ? " · tiled" : ""}{live ? ` · ${live.character.name ?? "connected"}` : ""}</span></>}{client?.error && <div className="bad small">{client.error}</div>}{profile.observation && <div className="dim small">Live · {profile.observation.character.name ?? "character"}{profile.observation.character.level != null ? ` · Lv ${profile.observation.character.level}` : ""}{profile.observation.map_id != null ? ` · map ${profile.observation.map_id}` : ""}</div>}{profile.goal && <div className="dim small">Goal · {profile.goal.goal} · <strong>{profile.goal.state}</strong>{profile.goal.current ? ` · now: ${profile.goal.current.label}` : ""}</div>}{editingCredentials && <div className="row gap credentials-row"><input aria-label={`${profile.label} email`} type="email" value={credentialEmail} placeholder="Ankama email" onChange={e => setCredentialEmail(e.target.value)} /><input aria-label={`${profile.label} password`} type="password" value={credentialPassword} placeholder="Password" onChange={e => setCredentialPassword(e.target.value)} /><button className="btn small" disabled={!credentialEmail || !credentialPassword} onClick={() => { void request("accounts.profile.credentials.save", { profile_id: profile.id, email: credentialEmail, password: credentialPassword }); setCredentialPassword(""); setCredentialsProfile(null); }}>Save to Keychain</button><button className="btn small" onClick={() => { setCredentialsProfile(null); setCredentialPassword(""); }}>Cancel</button></div>}{editingGoal && <div className="row gap credentials-row"><input aria-label={`${profile.label} goal`} value={profileGoalText} placeholder="e.g. Complete Incarnam, then Astrub quests" onChange={e => setProfileGoalText(e.target.value)} /><button className="btn small" disabled={!profileGoalText.trim()} onClick={() => { void request("accounts.profile.goal.start", { profile_id: profile.id, goal: profileGoalText.trim() }); setGoalProfile(null); setProfileGoalText(""); }}>Save goal</button><button className="btn small" onClick={() => setGoalProfile(null)}>Cancel</button></div>}</div><div className="row gap"><button className="btn small" onClick={() => { void request("accounts.profile.select", { profile_id: profile.id }); }}>View</button><button className="btn small" onClick={() => { setEditingProfile(profile.id); setEditedLabel(profile.label); }}>Rename</button><button className="btn small" onClick={() => { setCredentialsProfile(editingCredentials ? null : profile.id); setCredentialEmail(""); setCredentialPassword(""); }}>{profile.credentials_saved ? "Update login" : "Save login"}</button>{profile.credentials_saved && <button className="btn small" onClick={() => void request("accounts.profile.credentials.clear", { profile_id: profile.id })}>Forget login</button>}<button className="btn small" onClick={() => { setGoalProfile(editingGoal ? null : profile.id); setProfileGoalText(profile.goal?.goal ?? ""); }}>{profile.goal ? "Edit goal" : "Set goal"}</button>{profile.goal?.state === "paused" && <button className="btn small" onClick={() => void request("accounts.profile.goal.resume", { profile_id: profile.id })}>Resume goal</button>}{profile.goal?.state === "active" && <button className="btn small" onClick={() => void request("accounts.profile.goal.pause", { profile_id: profile.id })}>Pause goal</button>}<button className="btn small" disabled={!connected || st.dofus.state === "authenticating"} onClick={() => void request("dofus.authenticate", { profile_id: profile.id })}>Authenticate</button><button className="btn small" disabled={!connected || client?.state === "launched"} onClick={() => void request("dofus.launch", { profile_id: profile.id })}>Launch & listen</button>{client?.state === "launched" && <button className="btn small" disabled={!connected || quittingProfile !== null} onClick={() => void quitDofus(profile.id, profile.label)}>{quittingProfile === profile.id ? "Quitting…" : "Quit Dofus"}</button>}{live && <button className="btn small" onClick={() => { setSelectedAccount(live.account_id); void request("accounts.select", { account_id: live.account_id }); }}>Socket scope</button>}</div></div>; })}
        {(st.accounts.profiles?.length ?? 0) === 0 && <div className="profiles-empty">No profiles yet. Create one to save its login securely and launch its own Dofus session.</div>}
        <div className="connection-settings"><div><strong>Two-window layout</strong><span className="dim small"> · launch any two profiles, then tile them side by side. All clicks are serialized and focused by profile.</span>{st.dofus.error && st.dofus.state !== "external" && <div className="bad small">{st.dofus.error}</div>}</div><button className="btn small" disabled={!connected || (st.accounts.clients?.filter(client => client.state === "launched").length ?? 0) !== 2} onClick={() => void request("accounts.layout.two", {})}>Tile 2 clients</button></div>
      </section></div>}
      {createProfileOpen && <div className="modal-backdrop" onClick={() => setCreateProfileOpen(false)}><section className="create-profile-modal" onClick={e => e.stopPropagation()}>
        <div className="settings-head"><h2>Create profile</h2><button className="btn small" onClick={() => setCreateProfileOpen(false)}>Close</button></div>
        <p className="dim small">Create a profile, store its login in your macOS Keychain, and then continue straight into Ankama authentication. You still complete any Shield or MFA prompt yourself.</p>
        <label className="profile-name-field">Profile name<input autoFocus aria-label="New account profile" value={profileLabel} onChange={e => { setProfileLabel(e.target.value); setProfileCreateError(null); }} placeholder="e.g. Cra farmer" onKeyDown={e => { if (e.key === "Enter") void createProfile(); }} /></label>
        <label className="profile-name-field">Ankama email<input aria-label="Ankama email" type="email" value={newProfileEmail} onChange={e => { setNewProfileEmail(e.target.value); setProfileCreateError(null); }} placeholder="name@example.com" /></label>
        <label className="profile-name-field">Ankama password<input aria-label="Ankama password" type="password" value={newProfilePassword} onChange={e => { setNewProfilePassword(e.target.value); setProfileCreateError(null); }} onKeyDown={e => { if (e.key === "Enter") void createProfile(); }} /></label>
        {profileCreateError && <div className="profile-create-error">{profileCreateError}</div>}
        <div className="row gap"><button className="btn" disabled={!connected || !profileLabel.trim() || !newProfileEmail.trim() || !newProfilePassword} onClick={() => void createProfile()}>Create & authenticate</button><button className="btn small" onClick={() => setCreateProfileOpen(false)}>Cancel</button></div>
      </section></div>}
      {settingsOpen && <div className="modal-backdrop" onClick={() => setSettingsOpen(false)}><section className="settings-modal" onClick={e => e.stopPropagation()}>
        <div className="settings-head"><div><h2>Settings</h2><p className="dim small">Calibration, capture and session controls.</p></div><div><button className="btn small" onClick={() => void request("network.scan.refresh", {})}>↻ Refresh targets</button><button className="btn small" onClick={() => setSettingsOpen(false)}>Close</button></div></div>
        <InventoryCleanupSettings cleanup={st.network.inventory_cleanup} connected={connected} onSave={(selected, enabled, interval_minutes) => request("inventory.cleanup.set", { selected, enabled, interval_minutes })} onRun={() => request("inventory.cleanup.run", {})} onDump={() => request("inventory.cleanup.dump", {})} />
        <h3>Farming</h3>
        <label className="connection-settings">
          <div><strong>Collect water from visible wells</strong><div className="dim small">Pick up water along the farming route without taking detours.</div></div>
          <input type="checkbox" checked={st.network.collect_well_water ?? true}
            disabled={!connected || st.network.collect_well_water === undefined}
            onChange={e => void request("farming.wells.set", { enabled: e.target.checked })} />
        </label>
        <h3>Combat debug recording</h3>
        <div className="connection-settings"><div><strong>{st.network.combat_debug?.enabled ? "Recording on" : "Recording off"}</strong><div className="dim small">Records fight state, decisions, clicks and raw network packets locally, with no size limit. The packet capture includes all traffic on the selected network interface and may contain sensitive data; keep it private.</div>{st.network.combat_debug?.path && <div className="mono small">Log: {st.network.combat_debug.path}</div>}{st.network.combat_debug?.pcap_path && <div className="mono small">Packets: {st.network.combat_debug.pcap_path}</div>}{st.network.combat_debug?.error && <div className="bad small">{st.network.combat_debug.error}</div>}</div><button className="btn small" disabled={!connected} onClick={() => void request("combat.debug.set", { enabled: !st.network.combat_debug?.enabled })}>{st.network.combat_debug?.enabled ? "Stop recording" : "Start recording"}</button></div>
        <h3>Movement calibration</h3>
        <p className="dim small">Arms a temporary listen-only click observer. Make ordinary map moves; each click is accepted only after your own live movement packet confirms its destination. No timer, screen capture, or synthetic game clicks.</p>
        <div className="row gap calibration-actions"><button className="btn small" disabled={!connected || calibrationAction !== null || st.calibration?.state === "recording" || !st.network.result?.character?.entity_id} onClick={() => runCalibrationAction("start", "Starting click listener…", "Listening for your real map clicks.", () => request("grid.calibration.start", {}))}>{calibrationAction === "start" ? "Starting…" : st.calibration?.state === "recording" ? "Listening" : "Start listening"}</button><button className="btn small" disabled={!connected || calibrationAction !== null || st.calibration?.state !== "recording"} onClick={() => runCalibrationAction("stop", "Stopping listener…", "Listener stopped; your accepted samples were kept.", () => request("grid.calibration.stop", {}))}>{calibrationAction === "stop" ? "Stopping…" : "Stop listening"}</button><button className="btn small" disabled={!connected || calibrationAction !== null || (st.calibration?.accepted ?? 0) < 8} onClick={() => runCalibrationAction("fit", "Checking sample fit…", "Grid fit saved and ready for the overlay.", () => request("grid.calibration.fit", {}))}>{calibrationAction === "fit" ? "Checking…" : `Calibrate grid (${st.calibration?.accepted ?? 0}/8)`}</button><button className="btn small" disabled={!connected || calibrationAction !== null || !st.overlay?.dofus_window?.found} onClick={() => runCalibrationAction("overlay", "Updating grid overlay…", "Grid overlay updated.", () => request("grid.calibration.overlay", {}))}>{calibrationAction === "overlay" ? "Updating…" : "Toggle grid overlay"}</button><button className="btn small" disabled={!connected || calibrationAction !== null || !st.overlay?.dofus_window?.found} onClick={() => runCalibrationAction("adopt", "Saving current Dofus size…", "Current window size saved.", () => request("overlay.adopt_current", {}))}>{calibrationAction === "adopt" ? "Saving…" : "Save current size"}</button></div>
        {calibrationNotice && <div className={`calibration-feedback request ${calibrationAction ? "pending" : ""}`}><span>{calibrationNotice}</span></div>}
        {st.calibration && <div className={`calibration-feedback ${st.calibration.state === "error" || ((st.calibration.fit?.max_outside ?? 0) > 10) ? "bad" : st.calibration.fit ? "good" : ""}`}><span>{st.calibration.message}</span><span className="mono small">{st.calibration.accepted ?? 0} accepted · {st.calibration.waiting ?? 0} waiting</span></div>}
        {st.calibration?.fit && <div className={`mono small ${(st.calibration.fit.max_outside ?? 0) > 10 ? "bad" : "good"}`}>Fit: {st.calibration.fit.inliers} inliers · centre spread {st.calibration.fit.mean_error}px · max outside destination diamond {st.calibration.fit.max_outside ?? 0}px · coverage {st.calibration.fit.coverage}{(st.calibration.fit.max_outside ?? 0) > 10 ? " · not saved — remove the mismatched sample or add wider moves" : " · saved"}</div>}
        {movementSamples.length > 0 && <div className="calibration-samples">{movementSamples.map(sample => <div className={`calibration-row ${sample.state}`} key={sample.id}><span>#{sample.id}</span><span className="mono small">{Math.round(sample.x)}, {Math.round(sample.y)}</span><span>{sample.cell == null ? "—" : `cell ${sample.cell}`}</span><span className="dim small">{sample.state}{sample.residual != null ? ` · ${sample.residual}px` : sample.reason ? ` · ${sample.reason}` : ""}</span>{sample.state !== "excluded" && <button className="btn small" onClick={() => void request("grid.calibration.remove", { sample_id: sample.id })}>Remove</button>}</div>)}</div>}
        <h3>Allowed screen area</h3>
        <p className="dim small">Draw around the game map, excluding the quest tracker and other interface panels. Click to add corners; double-click the last corner to close and save. Map clicks and OCR use this area; interface buttons such as Prêt can be clicked outside it.</p>
        <div className="row gap calibration-actions"><button className="btn small" disabled={!connected} onClick={() => setDialogPreviewNonce(n => n + 1)}>Refresh preview</button><button className="btn small" disabled={!connected} onClick={() => { setDialogDrawing(true); setDialogAreaPoints([]); }}>{dialogDrawing ? "Drawing — click the preview" : "Draw new area"}</button><button className="btn small" disabled={!connected} onClick={() => { setDialogDrawing(false); setDialogAreaPoints([]); void request("dialog.ocr.area.reset", {}); }}>Clear saved area</button></div>
        {dialogDrawing && <div className="calibration-feedback request"><span>Drawing: click the game preview below to add corners. Double-click the last corner to save.</span></div>}
        <div className="dialog-ocr-calibration"><img src={dialogPreviewUrl} alt="Current Dofus capture for allowed area calibration" onError={() => dispatch({ t: "toast", kind: "error", text: "Could not capture Dofus. Open the game and grant Screen Recording." })} onClick={e => { if (e.detail > 1) return; const r = e.currentTarget.getBoundingClientRect(); const point = { x: Math.max(0, Math.min(1, (e.clientX - r.left) / r.width)), y: Math.max(0, Math.min(1, (e.clientY - r.top) / r.height)) }; if (!dialogDrawing) { setDialogDrawing(true); setDialogAreaPoints([point]); } else setDialogAreaPoints(points => [...points, point]); }} onDoubleClick={e => { e.preventDefault(); if (dialogAreaPoints.length < 3) { dispatch({ t: "toast", kind: "error", text: "Add at least three corners." }); return; } void request("dialog.ocr.area", { points: dialogAreaPoints }).then(ok => { if (ok) { setDialogDrawing(false); dispatch({ t: "toast", kind: "info", text: "Allowed area saved for this Dofus window size." }); } }); }} /><svg className="dialog-ocr-polygon" viewBox="0 0 100 100" preserveAspectRatio="none">{dialogDrawing ? <polyline points={dialogAreaPoints.map(p => `${p.x * 100},${p.y * 100}`).join(" ")} fill="none" stroke="#67d895" strokeWidth="2" vectorEffect="non-scaling-stroke" /> : <polygon points={dialogAreaPoints.map(p => `${p.x * 100},${p.y * 100}`).join(" ")} fill="#67d8951c" stroke="#67d895" strokeWidth="2" vectorEffect="non-scaling-stroke" />}</svg>{dialogAreaPoints.map((point, index) => <i key={index} className="dialog-ocr-point" style={{ left: `${point.x * 100}%`, top: `${point.y * 100}%` }}>{index + 1}</i>)}</div>
        <div className="dim small">{dialogDrawing ? `${dialogAreaPoints.length} corners · double-click the last corner to save` : st.dialogOcr.saved_area?.legacy ? "Previous rectangle shown for OCR only. Draw and save a polygon to protect clicks too." : st.dialogOcr.saved_area ? "Saved allowed area shown." : "Draw an area to restrict OCR and clicks."}</div>
        {dialogAreaPoints.length > 0 && <div className="calibration-samples" aria-label="Allowed area corners">{dialogAreaPoints.map((point, index) => <div className="calibration-row" key={index}><span>Corner {index + 1}</span><span className="mono small">{(point.x * 100).toFixed(1)}%, {(point.y * 100).toFixed(1)}%</span>{dialogDrawing && <button className="btn small" onClick={() => setDialogAreaPoints(points => points.filter((_, i) => i !== index))}>Remove</button>}</div>)}</div>}
        <h3>Session safety</h3><div className="connection-settings"><span className="dim small">Create a three-hour account session. It checkpoints pods/map and pauses at the bank threshold.</span><button className="btn small" disabled={!connected} onClick={() => void request("session.plan", { duration_minutes: 180 })}>Start 3h session</button></div>
      </section></div>}
    </main>
  );
}
