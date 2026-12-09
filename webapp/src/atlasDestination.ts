import type { AgentGoalStatus } from "./protocol";

/** A stopped goal's last route is history, not an active planned journey. */
export function goalAtlasDestination(status: AgentGoalStatus): number | null {
  if (!status.active || !status.run) return null;
  const run = status.run;
  return run.job_spec?.quest_subgoal?.regional_target_map
    ?? run.job_spec?.regional_target_map
    ?? (run.last_action?.action === "navigate_to_map" ? run.last_action.args?.map_id : null)
    ?? null;
}
