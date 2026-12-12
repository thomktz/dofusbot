// Mirrors shared/protocol.md §2 (v1). Keep in sync with the doc; do not invent fields.

export const PROTOCOL_VERSION = 1;

// ---- §2.3 Types -----------------------------------------------------------

export type Mode = "observe" | "assist" | "auto";
// observe: perceive + plan, never act. assist: propose next action, wait for steer.step. auto: act.

export type AgentState = "idle" | "running" | "paused" | "stopped" | "error";

export interface AgentStatus {
  state: AgentState;
  mode: Mode;
  goal: string | null;
  task: string | null;
  proposed: Action | null;
  loop_hz: number;
  last_decision_ms: number | null;
  llm: { backend: "ollama" | "mlx" | "mock"; model: string; busy: boolean };
  control: { connected: boolean; permissions: { accessibility: boolean; screen_recording: boolean } };
  error: string | null;
  uptime_s: number;
}

export type Screen = "unknown" | "loading" | "world" | "fight" | "dialog" | "popup" | "menu";

export type PoiKind = "npc" | "zaap" | "zaapi" | "bank" | "workshop" | "resource" | "monster" | "door" | "other";

export interface GameState {
  screen: Screen;
  confidence: number;
  map: { coords: [number, number] | null; area: string | null; sub_area: string | null };
  character: {
    name: string | null; level: number | null;
    hp: number | null; hp_max: number | null;
    pa: number | null; pm: number | null;
    pods: number | null; pods_max: number | null;
    kamas: number | null;
  };
  fight: FightState | null;
  dialog: { npc: string | null; text: string; options: { index: number; text: string }[] } | null;
  quest: { name: string; step: string | null; objective: string | null } | null;
  pois: { kind: PoiKind; name: string; coords: [number, number] | null; cell: number | null }[];
  updated_at: number;
}

export interface Fighter {
  id: string; name: string; team: "ally" | "enemy"; is_self: boolean;
  cell: number | null; hp: number | null; hp_max: number | null;
  pa?: number | null; pm?: number | null;
}

export interface FightState {
  phase: "placement" | "my_turn" | "enemy_turn" | "ended";
  turn: number;
  timer_s: number | null;
  fighters: Fighter[];
  blocked_cells: number[];
  reachable_cells: number[];
}

export type LogLevel = "debug" | "info" | "warn" | "error";
export type LogSource = "brain" | "planner" | "llm" | "perception" | "control" | "server" | "user" | "protocol";

export interface LogEntry {
  ts: number;
  level: LogLevel;
  source: LogSource;
  message: string;
  action?: Action;
}

export interface Rect { x: number; y: number; w: number; h: number }

export interface OverlayStatus {
  dofus_window: { found: boolean; title: string | null; pid: number | null; frame: Rect | null };
  slot: Rect | null;
  aligned: boolean;
  keep_on_top: boolean;
  calibrated: boolean;
}

export interface SlotReport {
  rect_css: Rect;
  window: { screen_x: number; screen_y: number; outer_w: number; outer_h: number; inner_w: number; inner_h: number };
  dpr: number;
  zoom_hint: number;
  estimate_screen: Rect;
}

/** One plate from the "Locate NPCs" scan (entity key held, npcs.list_npcs). x/y = window points. */
export interface NpcEntity {
  name: string;
  kind: "npc" | "monster";
  level: number | null;
  group_size: number | null;
  x: number; y: number;
  cell: number | null;
  conf: number;
  xp?: number | null;
  members?: { name: string; level: number }[] | null;
}

export interface NpcsList { coords: [number, number] | null; entities: NpcEntity[] }

export interface NetworkScanMember { monster_id: number; name: string | null; grade: number | null; level: number | null; levels: number[]; raw_field_4: number | null; xp?: number | null }
export interface NetworkScanGroup { entity_id: number; cell: number | null; members: NetworkScanMember[] }
export interface NetworkScanPlayer { entity_id: number; name: string | null; cell: number | null }
export interface NetworkFightMonster { monster_id: number; name: string | null; grade: number | null; level: number | null; cell?: number | null }
export interface NetworkFightEvent { offset: number; type: string; kind: string; actor_id?: number; cell?: number; turn?: number; team?: number; name?: string; monster_id?: number; grade?: number; level?: number; hp?: number; hp_max?: number; pa?: number; pm?: number; action_id?: number; source_id?: number; target_cells?: number[]; target_ids?: number[]; effect_codes?: number[]; spell_id?: number; destination_cell?: number; target_id?: number; delta?: number; hp_loss?: number; dead_id?: number; start_cell?: number; end_cell?: number; path_cells?: number[] }
export interface NetworkTerrain { map_id?: number; walkable: number; walkable_cells?: number[]; blocked: number[]; holes: number[]; los_blocked?: number[]; red: number[]; blue: number[]; source?: string; source_path?: string }
export interface NetworkCharacter { name?: string | null; level: number | null; experience: number | null; experience_next: number | null; experience_floor?: number | null; hp: number | null; hp_max: number | null; pa: number | null; pm: number | null; entity_id?: number | null; cell?: number | null }
export interface NetworkInventory { kamas: number | null; weight: number | null; weight_max: number | null; objects: { uid: number | null; quantity: number | null; gid: number | null; position: number | null; container?: "bag" | "equipped" | "other"; position_name?: string | null; name?: string | null; type_id?: number | null; level?: number | null; icon_id?: number | null }[] }
export interface NetworkMarket { observed: boolean; open?: boolean; house_open?: boolean; mode?: "buy" | "sell" | null; slots_max: number | null; listings: { gid: number | null; uid: number | null; quantity: number | null; price: number | null }[]; prices: Record<string, { minimum_prices: number[]; average_price: number | null }> }
export interface NetworkJob { job_id: number | null; name?: string | null; level: number | null; xp: number | null; xp_floor: number | null; xp_next: number | null; update_offset?: number | null }
export interface NetworkProtocolEvent { offset: number; alias: string; size: number; scalar_fields: Record<string, number[]> }
export interface NetworkChallenge { id: number; state?: number; xp_bonus?: number; drop_bonus?: number; success?: boolean; targets?: { actor_id?: number | null; cell?: number | null }[] }
export interface NetworkFightSnapshot { active: boolean; phase: string; map_id?: number | null; turn?: number | null; challenge_proposals?: NetworkChallenge[]; challenges?: NetworkChallenge[]; fighters: { id: number; cell?: number | null; team?: number | null; alive?: boolean; kind?: string; monster_id?: number; name?: string | null; grade?: number | null; level?: number | null; hp?: number | null; hp_max?: number | null; pa?: number | null; pm?: number | null }[]; events: NetworkFightEvent[]; monster_records: NetworkFightMonster[]; player_records: NetworkScanPlayer[] }
export interface NetworkDialog { actor_id?: number | null; npc_id?: number | null; npc_name?: string | null; message_id?: number | null; text?: string | null; params?: string[]; replies?: number[]; options?: { reply_id: number; text?: string | null }[]; stages?: { message_id?: number | null; text?: string | null; params?: string[]; replies?: number[]; options?: { reply_id: number; text?: string | null }[] }[] }
export interface NetworkSpellEffect { action_id?: number | null; element?: number | null; min?: number | null; max?: number | null; value?: number | null; duration?: number | null; target_mask?: string | null; zone?: { shape?: number | null; param1?: number | null; param2?: number | null } }
export interface NetworkSpell { spell_id: number; level?: number | null; available?: boolean; name?: string | null; description?: string | null; icon_id?: number | null; ap_cost?: number | null; min_range?: number | null; range?: number | null; critical_hit_probability?: number | null; max_cast_turn?: number | null; max_cast_target?: number | null; max_global_cast_turn?: number | null; min_cast_interval?: number | null; initial_cooldown?: number | null; global_cooldown?: number | null; min_player_level?: number | null; effects?: NetworkSpellEffect[] }
export interface NetworkShortcut { bar: number; slot: number; kind: "item" | "spell" | "unknown"; gid?: number | null; spell_id?: number | null; name?: string | null; icon_id?: number | null }
export interface NetworkQuestObjective { objective_id: number; reached?: boolean; params?: string[]; completion?: { current: number; max: number } | null; type_id?: number | null; type_name?: string | null; description?: string | null; dialog_id?: number | null; map_id?: number | null; coords?: { x: number; y: number } | null; parameters?: Record<string, number>; parameter_labels?: Record<string, string> }
export interface NetworkQuest { quest_id: number; name?: string | null; level_min?: number | null; step_id?: number | null; step_name?: string | null; step_description?: string | null; objective_ids?: number[]; objectives?: NetworkQuestObjective[] }
export interface NetworkScanResult { packets: number; bytes: number; groups: NetworkScanGroup[]; players: NetworkScanPlayer[]; fight_monsters: NetworkFightMonster[]; fight_players?: NetworkScanPlayer[]; fight_events?: NetworkFightEvent[]; fight?: NetworkFightSnapshot; placement_moves?: number[]; fight_map_id?: number | null; map_id?: number | null; map_position?: { x: number; y: number; sub_area_id?: number | null; subarea_name?: string | null; area_name?: string | null; world_map?: number | null }; map_events?: { kind: string; type: string; offset: number }[]; interactives?: { id: number; cell: number | null; gfx_id?: number | null; available?: boolean | null; state?: number | null; name?: string | null; kind?: string; resource_name?: string | null; resource_id?: number | null; icon_id?: number | null; job_name?: string | null; level_min?: number | null; skills?: number[]; skill_instances?: { skill_id: number; skill_instance_uid: number | null; name_id?: number | null }[] }[]; stated_elements?: { id: number | null; state: number | null }[]; character?: NetworkCharacter; inventory?: NetworkInventory; market?: NetworkMarket; jobs?: NetworkJob[]; dialog?: NetworkDialog | null; spells?: NetworkSpell[]; shortcuts?: NetworkShortcut[]; quests?: { active: NetworkQuest[]; completed: { quest_id: number }[] }; protocol_events?: NetworkProtocolEvent[]; capture_path?: string; terrain?: NetworkTerrain; world?: Record<string, unknown> }
export interface NetworkScanStatus { state: "idle" | "listening" | "capturing" | "ready" | "error"; result: NetworkScanResult | null; error: string | null; collect_well_water?: boolean; inventory_cleanup?: { character_id: number | null; enabled: boolean; selected: number[]; status: string; interval_minutes: number; next_in_seconds: number | null; manual_pending: boolean; items: { gid: number; name: string | null; icon_id: number | null; quantity: number }[] }; auto_fight?: { policy?: "solver" | "rl"; fallback?: string | null; enabled: boolean; state: string; detail: string; turn: number | null; plan?: string[]; points?: { pa: number; pm: number; range?: number } | null; modelled_spells?: { id: number | null; name: string; key: string; ap: number; range: number; unmodelled_effects?: number[] }[]; unmodelled_spells?: { id: number; name?: string | null; reason: string }[] }; combat_debug?: { enabled: boolean; path: string | null; pcap_path: string | null; error: string | null }; quest_progress?: QuestProgressStatus }
export interface DofusStatus { state: "idle" | "authenticating" | "authenticated" | "launching" | "launched" | "external" | "mock" | "error"; app: string; launcher?: string; pid?: number; error: string | null }

/** What the phase planner is doing (dashboard fight flow). */
export interface PlannerStatus {
  goal: string | null;
  skill: string | null;
  attention: string | null;      // why it stopped and needs you
  halted: string | null;
  outcome: { status: string; reason: string } | null;
  fight: { in_turn: boolean; pa_left: number | null; pm_left: number | null; plan: string | null } | null;
  attack_target: string | null;
  preview?: string | null;       // terrain preview during placement: "preview parsed, ready" or why not
  armed?: boolean;               // "Start" pressed: window aligned + kept in front, buttons primed
  error?: string;
}

export interface AgentGoalStatus {
  active: boolean;
  challenge_bonus_preference_available?: boolean;
  /** True while an inference request for this goal is active. */
  llm_active?: boolean;
  /** What the goal loop is doing now. Thinking means the local model owns
   * this step; waiting always names the external confirmation it needs. */
  activity?: { state: "idle" | "thinking" | "runner" | "reviewing" | "combat" | "waiting" | "paused" | "completed" | "error"; detail: string };
  run: {
    account_id: number; goal: string; job_kind?: "questing" | "farming" | "combat" | "supervisor"; state: "running" | "waiting_confirmation" | "paused" | "completed" | "error";
    job?: { version: number; kind: string; state: string; target?: string | null; region?: string | null; parent_goal?: string | null; parent_objective?: string | null; completion: { kind: string; target?: number; current?: number | null; at?: number }[]; latest_result?: { kind: string; target?: string | null; outcome: string; reason: string; have?: number | null; target_quantity?: number | null; stats?: { wins?: number; fights?: number; fight_xp?: number; xp_gained?: number | null; xp_partial?: boolean; kamas?: number } } | null };
    job_spec?: {
      engine?: "deterministic_regional" | string;
      llm_role?: "supervise_exceptions_only" | string;
      target_kind?: "resource" | "monster" | string;
      resource?: string | null;
      monster?: string | null;
      min_pack_size?: number;
      max_pack_size?: number;
      challenge_bonus?: "auto" | "xp" | "drop";
      user_max_total_level?: number;
      user_min_total_level?: number;
      user_min_pack_size?: number;
      user_max_pack_size?: number;
      fight_hp_percent?: number;
      pending_farming_limits?: { min_level: number | null; max_level: number | null; min_size: number | null; max_size: number | null; fight_hp_percent?: number };
      user_total_level_baseline?: number;
      target_level?: number;
      progression?: { phase?: string; start_level?: number; current_level?: number; max_pack_size?: number; max_level_ratio?: number; reason?: string; observations_total?: number; review_error?: string; equipment_recommendations?: Array<{ uid: number; name?: string; reason: string }>; model_review?: { target?: string | null; target_map_id?: number | null; reason: string; next_steps: string[] }; observations?: Array<{ fight_id: string; outcome?: number; hp_loss_fraction?: number | null; duration_seconds?: number | null }> };
      on_complete?: "leave_open" | "quit_game";
      parse_source?: "llm" | "fallback";
      stats?: { character_id?: number; xp_gained?: number | null; xp_partial?: boolean; fight_xp?: number; fight_xp_records?: number; fights?: number; wins?: number; kamas?: number; direct_kamas_per_hour?: number | null; resource_value?: number; resource_value_per_hour?: number | null; resource_unpriced?: number; resource_unknown_category?: number; inventory_observed?: boolean; fight_intervals_count?: number; fight_interval_average_seconds?: number | null; resource_gains?: Record<string, { name: string; quantity: number }>; nodes_harvested?: number; harvested_resources?: Record<string, { name: string; quantity: number; nodes: number }>; profession_xp?: Record<string, { name: string; xp: number }>; mobs_killed?: number };
      region?: string | null;
      regional_target_map?: number | null;
      scope?: { requested?: string; label?: string; kind?: "area" | "subarea" | "region" | string; map_count?: number };
      duration_minutes?: number | null;
      started_at?: number;
      ends_at?: number;
      remaining_seconds?: number;
      map_memory?: Record<string, { seen_at?: number; visited?: number; ready_count?: number }>;
      quest_preparation_active?: boolean;
      quest_objective_focus?: { quest_id: number; quest?: string | null; step_id?: number | null;
        objective_id: number; label?: string | null };
      bank_trip?: { stage: "outbound" | "transferring" | "returning"; direction: "deposit" | "withdraw"; origin_map: number; origin_cell: number;
        confirmed: BankTransfer[]; pending_transfer?: BankTransfer; itinerary: { map_hops: number } };
      profession_goal?: { region: string; revision: number; plan?: ProfessionPlan | null };
      then_professions?: { region: string; revision: number; plan?: ProfessionPlan | null };
      workflow?: { title: string; current_index: number; bank_at_pods?: number | null; steps: Array<{
        id: number; type: string; status: string; region?: string; item_id?: number; quantity?: number; crafted?: number; min_pack_size?: number; pods_percent?: number;
        progress?: {
          state?: string; pods_percent?: number; target_percent?: number;
          items?: Array<{ item_id: number; have: number; target_quantity: number; missing: number }>;
          confirmed?: BankTransfer[];
          itinerary?: { map_hops: number } | null;
          xp?: { observed_xp: number; measured_crafts: number; unknown_crafts: number };
        };
      }> };
      quest_preparation_phase?: { mode: "llm"; quest_id?: number; quest?: string; objective?: string; recipe?: { name?: string; job_id?: number; skill_id?: number }; requirements?: { item_id: number; resource: string; have: number; target_quantity: number; missing: number }[] };
      guide_delivery_preparation?: { requirements: {
        item_id: number; resource: string; have: number; target_quantity: number; missing: number;
        purchase?: { coords: [number, number] } | null; selected_source?: string | null;
        sources?: { kind: string; label: string; coords?: [number, number]; evidence?: string; priority?: "last_resort"; failed?: string;
          subareas?: { subarea_id: number; subarea_name?: string }[];
          professions?: { name?: string; min_level: number }[];
          recipe?: { job_name?: string; level: number; ingredients?: { name?: string; quantity: number }[] };
          monsters?: { id: number; name?: string }[];
          offers?: { npc: string; reply: string; price: number; observed_locations?: { map_id: number; x?: number; y?: number }[] }[];
        }[];
      }[] };
      quest_subgoal?: { resource: string; item_id: number; target_quantity: number; have: number | null; target_kind?: "resource" | "monster"; monster?: string | null; region?: string | null; regional_target_map?: number | null; parent_objective?: string | null; recipe?: string | null; source?: string; prefer_fights?: boolean; resource_names?: string[]; gatherable_item_ids?: number[]; potential_drop_monster_ids?: number[]; requirements?: { item_id: number; resource: string; have: number; target_quantity: number; missing: number; recipes?: string[] }[] };
      guide_context?: { quest_id: number; found?: boolean; guide?: { title?: string; url?: string } };
      guide_goal?: { id: number; character_id: number; current_quest_id?: number; current_quest_name?: string };
      multi_quest_guide_preparation?: { state: "preparing" | "ready" | "interrupted"; total: number; prepared: number; current?: string | null };
    };
    steps: number; last_narration: string | null; last_action: { action?: string; reason?: string; args?: { map_id?: number } } | null;
    confirmed_quest_actions?: { label: string; at: number }[];
    current_quest_action?: string | null;
    error: string | null; updated_at: number;
    messages?: { at: number; role: "user" | "agent" | "system"; text: string; kind?: string }[];
    history?: { at: number; kind: string; state?: string; error?: string | null }[];
    guidance?: string[];
  } | null;
}

export interface BankTransfer { item_id: number; name: string | null; quantity: number; pods_freed?: number | null }

export interface ProfessionPlanRequest { targets: { job_id: number; level: number }[]; region: string; bank_at_pods: number | null }
export interface ProfessionPlan {
  state: "complete" | "waiting" | "blocked" | "planned";
  region: string; reason?: string; bank_stock_evidence: "live" | "previous_visit" | "unknown";
  targets: { job_id: number; name: string; level: number | null; target_level: number; xp_to_next: number | null; state: string }[];
  batch: {
    job_id: number; kind: "gather" | "craft"; name: string; quantity: number; xp: number | null;
    xp_estimate: { xp_per_unit: number | null; xp_per_action?: number; units_per_action?: number; samples: number; evidence: string };
    seconds: number; peak_pods: number | null; map_hops: number;
    steps: { type: "gather" | "craft" | "withdraw" | "bank"; item_id?: number; name?: string; quantity?: number;
      items?: { item_id: number; name: string | null; quantity: number }[];
      location: { map_id?: number; evidence: string } }[];
    ingredients: { item_id: number; name: string; quantity: number; bag: number; bank: number }[];
  } | null;
}

export interface QuestProgressStatus {
  source: string;
  goal?: string | null;
  reason?: string;
  step_progress?: { completed: number; total: number } | null;
  current_action_id: string | null;
  timeline_coordinates?: Record<string, [number, number]>;
  summary?: { successes: number; quests: number; route_actions: number; optimiser: string };
  quests: { quest_id: number; name: string | null; nodes: { id: string; label: string; kind: "quest" | "step" | "objective" | "interactive" | "success"; status: "done" | "doing" | "planned" | "available" }[]; edges: { from: string; to: string; status: "done" | "planned" | "available" }[] }[];
  actions: { id: string; quest_id: number; step_id: number; label: string; status: "done" | "doing" | "will_do"; map_id?: number | null; objective_id?: number | null; element_id?: number; cell?: number; route_rank?: number; deferred_reason?: string }[];
}

/** "Optional on every action: reason, cell (for display)" — §2.3 comment under Action. */
export interface ActionMeta { reason?: string; cell?: number }

export type Action = ActionMeta & (
  | { kind: "click"; x: number; y: number; button?: "left" | "right"; double?: boolean }
  | { kind: "move"; x: number; y: number }
  | { kind: "drag"; x: number; y: number; to_x: number; to_y: number }
  | { kind: "key"; key: string; modifiers?: ("cmd" | "ctrl" | "alt" | "shift")[] }
  | { kind: "type"; text: string }
  | { kind: "scroll"; x: number; y: number; dy: number }
  | { kind: "wait"; ms: number }
);

// ---- §2.1 Server -> client ------------------------------------------------

export interface ServerPayloads {
  "hello": { version: number; server: string; mock: boolean };
  "agent.status": AgentStatus;
  "game.state": GameState;
  "log.entry": LogEntry;
  "log.history": { entries: LogEntry[] };
  "overlay.status": OverlayStatus;
  "frame.preview": { jpeg_b64: string; width: number; height: number };
  "npcs.list": NpcsList;
  "network.scan.status": NetworkScanStatus;
  "dofus.status": DofusStatus;
  "transport.status": { state: "offline" | "connecting" | "ready" | "error"; session_id: string | null; error: string | null; uid: number; sent: number };
  "accounts.status": { active_account_id: number; active_profile_id?: string | null; mode: "independent"; model_runtime: "shared"; accounts: { account_id: number; profile_id?: string | null; session_id: string | null; map_id: number | null; character: { id: number | null; name: string | null; level: number | null } }[]; profiles?: { id: string; label: string; authenticated: boolean; credentials_saved?: boolean; authentication?: "ready" | "not_authenticated"; authenticated_at?: number | null; observation?: { map_id: number | null; character: { name: string | null; level: number | null; hp: number | null; hp_max: number | null } } | null; goal?: { profile_id: string; goal: string; state: string; subgoals: { kind: string; label: string }[]; current_subgoal: number; current?: { kind: string; label: string } | null; updated_at: number; error?: string | null } | null }[]; clients?: { profile_id: string; zaap_port: number; state: string; pid: number | null; error: string | null }[]; window_slots?: Record<string, { profile_id: string; x: number; y: number; w: number; h: number; pid: number; actual: { x: number; y: number; w: number; h: number }; note?: string | null }> };
  "planner.status": PlannerStatus;
  "agent.goal.status": AgentGoalStatus;
  "quest.progress.status": QuestProgressStatus;
  "dialog.ocr.status": { state: "idle" | "matched" | "fallback" | "not_found" | "error"; expected: string | null; lines: { region: string; text: string; confidence: number }[]; match: { text: string; score: number; x: number; y: number } | null; error: string | null; saved_area?: { points: { x: number; y: number }[]; legacy?: boolean } | null };
  "ack": { ok: boolean; error?: string };
  "calibration.status": { state: string; message: string; samples: number | { id: number; x: number; y: number; cell: number | null; state: string; reason?: string | null; residual?: number | null }[]; accepted?: number; waiting?: number; fit?: { mean_error: number; max_error: number; mean_outside?: number; max_outside?: number; inliers: number; outliers: number; coverage: number } | null; cell?: number; screen?: [number, number]; relative?: [number, number] };
}

// ---- §2.2 Client -> server ------------------------------------------------

export interface ClientPayloads {
  "steer.goal": { text: string };
  "steer.pause": Record<string, never>;
  "steer.resume": Record<string, never>;
  "steer.mode": { mode: Mode };
  "steer.kill": Record<string, never>;
  "steer.reset": Record<string, never>;
  "steer.step": Record<string, never>;
  "slot.report": SlotReport;
  "overlay.align": Record<string, never>;
  "overlay.calibrate": Record<string, never>;
  "overlay.adopt_current": Record<string, never>;
  "grid.calibrate.cell": { cell: number };
  "grid.calibrate.player": Record<string, never>;
  "grid.calibration.start": Record<string, never>;
  "grid.calibration.stop": Record<string, never>;
  "grid.calibration.reset": Record<string, never>;
  "grid.calibration.remove": { sample_id: number };
  "grid.calibration.fit": Record<string, never>;
  "grid.calibration.overlay": Record<string, never>;
  "preview.subscribe": { enabled: boolean };
  "session.start": Record<string, never>;
  "npcs.scan": Record<string, never>;
  "network.scan.start": Record<string, never>;
  "network.scan.stop": Record<string, never>;
  "network.scan.refresh": Record<string, never>;
  "combat.debug.set": { enabled: boolean };
  "dofus.launch": { profile_id?: string };
  "dofus.close": { profile_id: string };
  "launcher.open": {};
  "dofus.authenticate": { profile_id?: string };
  "accounts.select": { account_id: number };
  "accounts.refresh": Record<string, never>;
  "accounts.profile.select": { profile_id: string };
  "accounts.profile.open": { profile_id: string };
  "accounts.profile.create": { label: string };
  "accounts.profile.onboard": { label: string; email: string; password: string };
  "accounts.profile.rename": { profile_id: string; label: string };
  "accounts.profile.credentials.save": { profile_id: string; email: string; password: string };
  "accounts.profile.credentials.clear": { profile_id: string };
  "accounts.profile.goal.start": { profile_id: string; goal: string };
  "accounts.profile.goal.pause": { profile_id: string };
  "accounts.profile.goal.resume": { profile_id: string };
  "accounts.layout.two": Record<string, never>;
  "npcs.attack": { entity_id?: number; index?: number; name?: string; cell?: number; auto?: boolean };
  "npcs.talk": { entity_id: number; cell: number };
  "dialog.reply": { reply_id: number };
  "dialog.ocr.dump": Record<string, never>;
  "dialog.ocr.area": { points: { x: number; y: number }[] };
  "dialog.ocr.area.reset": Record<string, never>;
  "dialog.leave": Record<string, never>;
  "agent.intent": { action: string; args?: Record<string, unknown>; reason?: string };
  "agent.propose_next": { goal: string };
  "agent.step": { goal: string };
  "agent.goal.start": { goal: string; on_complete?: "leave_open" | "quit_game" };
  "agent.workflow.start": { title: string; steps: Record<string, unknown>[]; bank_at_pods?: number | null; use_bank_for_crafts?: boolean; duration_minutes?: number };
  "agent.professions.start": ProfessionPlanRequest;
  "agent.goal.pause": Record<string, never>;
  "agent.goal.reset": Record<string, never>;
  "agent.goal.resume": Record<string, never>;
  "agent.chat.send": { text: string };
  "agent.challenge_bonus.set": { bonus: "auto" | "xp" | "drop" };
  "farming.wells.set": { enabled: boolean };
  "agent.farming_limits.set": { min_level: number | null; max_level: number | null; min_size: number | null; max_size: number | null; fight_hp_percent?: number };
  "agent.farming_composition.set": { excluded: string[] };
  "world.navigate": { target_map_id: number };
  "map.go_to_cell": { cell: number };
  "quest.next": Record<string, never>;
  "quest.progress.refresh": Record<string, never>;
  "session.plan": { duration_minutes: number; jobs?: Record<string, unknown>[] };
  "interactives.use": { id: number; cell: number };
  "inventory.use": { object_uid: number };
  "inventory.cleanup.set": { selected: number[]; enabled: boolean; interval_minutes: number };
  "inventory.cleanup.run": Record<string, never>;
  "inventory.cleanup.dump": Record<string, never>;
  "fight.start": { auto?: boolean };
  "fight.semi_auto": Record<string, never>;
  "fight.auto.stop": Record<string, never>;
  "map.move": { direction: "up" | "down" | "left" | "right" };
}

export type ServerType = keyof ServerPayloads;
export type ClientType = keyof ClientPayloads;

export interface Envelope<T extends string, P> { type: T; ts: number; id?: string; payload: P }

export type ServerMessage = { [K in ServerType]: Envelope<K, ServerPayloads[K]> }[ServerType];
export type ClientMessage = { [K in ClientType]: Envelope<K, ClientPayloads[K]> }[ClientType];

export const SERVER_TYPES: readonly ServerType[] = [
  "hello", "agent.status", "game.state", "log.entry", "log.history", "overlay.status", "frame.preview",
  "npcs.list", "network.scan.status", "dofus.status", "transport.status", "accounts.status", "planner.status", "agent.goal.status", "dialog.ocr.status", "calibration.status", "ack",
];

/** Minimal structural validation of an incoming frame. Returns null if it is not a known server message. */
export function parseServerMessage(raw: string): ServerMessage | null {
  let obj: unknown;
  try { obj = JSON.parse(raw); } catch { return null; }
  if (!obj || typeof obj !== "object") return null;
  const m = obj as { type?: unknown; payload?: unknown };
  if (typeof m.type !== "string" || !(SERVER_TYPES as readonly string[]).includes(m.type)) return null;
  if (!m.payload || typeof m.payload !== "object") return null;
  return obj as ServerMessage;
}

export function describeAction(a: Action): string {
  let s: string;
  switch (a.kind) {
    case "click": s = `${a.double ? "double-" : ""}${a.button === "right" ? "right-" : ""}click (${r(a.x)}, ${r(a.y)})`; break;
    case "move": s = `move (${r(a.x)}, ${r(a.y)})`; break;
    case "drag": s = `drag (${r(a.x)}, ${r(a.y)}) → (${r(a.to_x)}, ${r(a.to_y)})`; break;
    case "key": s = `key ${[...(a.modifiers ?? []), a.key].join("+")}`; break;
    case "type": s = `type "${a.text}"`; break;
    case "scroll": s = `scroll ${a.dy > 0 ? "+" : ""}${a.dy} at (${r(a.x)}, ${r(a.y)})`; break;
    case "wait": s = `wait ${a.ms} ms`; break;
  }
  if (a.cell != null) s += ` · cell ${a.cell}`;
  return s;
}
const r = (n: number) => Math.round(n);
