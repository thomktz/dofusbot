import { describe, expect, it } from "vitest";
import { levelExperience } from "./experience";
import type { NetworkCharacter } from "./protocol";

const character = (experience: number, experience_floor: number | null, experience_next: number): NetworkCharacter =>
  ({ experience, experience_floor, experience_next, level: 1, hp: null, hp_max: null, pa: null, pm: null });

describe("levelExperience", () => {
  it("subtracts the current level floor from both values", () => {
    expect(levelExperience(character(55950, 50500, 61000))).toEqual({ value: 5450, max: 10500 });
  });
  it("does not present unknown or inconsistent bounds as level progress", () => {
    expect(levelExperience(character(55950, null, 61000))).toBeNull();
    expect(levelExperience(character(55950, 56000, 61000))).toBeNull();
    expect(levelExperience(character(62000, 50500, 61000))).toBeNull();
  });
});
