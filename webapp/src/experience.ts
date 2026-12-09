import type { NetworkCharacter } from "./protocol";

/** XP within the current level; lifetime XP remains available on the character. */
export function levelExperience(character: NetworkCharacter | null | undefined): { value: number; max: number } | null {
  const total = character?.experience;
  const floor = character?.experience_floor;
  const next = character?.experience_next;
  if (total == null || floor == null || next == null || floor < 0 || next <= floor || total < floor || total > next) return null;
  return { value: total - floor, max: next - floor };
}
