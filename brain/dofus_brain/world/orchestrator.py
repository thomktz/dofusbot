"""LLM-facing world tools and proposal boundary.

The local model may inspect canonical state and propose an intent. It cannot
press keys or mutate the game directly; a controller will validate/execute a
proposal in a later, explicitly enabled mode.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from ..llm.base import LLMClient, LLMError
from ..llm.coordinator import SharedLLMCoordinator
from ..managed_transport import GameIntent
from ..game.grid import Grid
from .state import WorldState


def guide_preparation_excerpt(sections: list[str], requirements: list[dict], limit: int = 2200) -> str:
    """Keep source instructions for missing ingredients ahead of recipe lists."""
    missing = [str(item.get("resource") or item.get("name") or "").casefold()
               for item in requirements if int(item.get("missing") or 0) > 0]
    chosen: list[str] = []
    source_words = ("acheter", "vend", "taverne", "récolt", "recolt", "drop", "obtenir", "buy", "sold", "gather")
    matches = [i for i, text in enumerate(sections)
               if any(len(term) >= 3 and term in text.casefold() for term in missing)]
    matches.sort(key=lambda i: (not any(word in sections[i].casefold() for word in source_words), i))
    for i in matches:
        for j in (i, i + 1, i - 1):
            if not 0 <= j < len(sections):
                continue
            section = sections[j]
            if section not in chosen:
                chosen.append(section)
    return "\n".join(chosen or sections)[:limit]


@dataclass(frozen=True)
class WorldIntent:
    action: str
    args: dict[str, Any]
    reason: str = ""


class InteractiveSkillUnavailable(ValueError):
    """A selected interactive has no enabled skill in the current snapshot."""


class WorldToolRegistry:
    """Typed proposal surface over one protocol-derived world snapshot.

    This class has no socket/controller dependency.  It validates model output
    against the current snapshot and can turn a validated proposal into a
    ``GameIntent`` for the managed transport later.
    """

    def __init__(self, state: WorldState):
        self.state = state

    def observe(self) -> dict[str, Any]:
        return self.state.agent_context()

    def schema(self) -> list[dict[str, Any]]:
        return [
            {"name": "observe_world", "description": "Read the full actionable protocol-derived world state.",
                            "parameters": {"type": "object", "properties": {}, "additionalProperties": False}},
            {"name": "wait_for_update", "description": "Wait for the next authoritative protocol update when no safe action is available.",
             "parameters": {"type": "object", "properties": {}, "additionalProperties": False}},
            {"name": "finish_goal", "description": "Finish the current goal only when its requested outcome is confirmed.",
             "parameters": {"type": "object", "properties": {}, "additionalProperties": False}},
            {"name": "talk_to_npc", "description": "Open the default dialogue with a visible NPC.",
             "parameters": {"type": "object", "properties": {"entity_id": {"type": "integer"}},
                            "required": ["entity_id"], "additionalProperties": False}},
            {"name": "attack_monster_group", "description": "Engage a visible monster group.",
             "parameters": {"type": "object", "properties": {"entity_id": {"type": "integer"}},
                            "required": ["entity_id"], "additionalProperties": False}},
            {"name": "choose_dialogue_reply", "description": "Choose one currently visible NPC reply.",
             "parameters": {"type": "object", "properties": {"reply_id": {"type": "integer"}},
                            "required": ["reply_id"], "additionalProperties": False}},
            {"name": "leave_dialogue", "description": "Close the current NPC dialogue.",
             "parameters": {"type": "object", "properties": {}, "additionalProperties": False}},
            {"name": "use_interactive", "description": "Use a visible enabled resource/interactive element.",
             "parameters": {"type": "object", "properties": {"element_id": {"type": "integer"}},
                            "required": ["element_id"], "additionalProperties": False}},
            {"name": "navigate_to_map", "description": "Follow one installed world-graph leg toward a verified destination map ID; wait for a live map update before continuing.",
             "parameters": {"type": "object", "properties": {"map_id": {"type": "integer"}},
                            "required": ["map_id"], "additionalProperties": False}},
            {"name": "go_to_resource_auction", "description": "Travel to the verified Astrub resource auction at [4,-17], open it and select Vente.",
             "parameters": {"type": "object", "properties": {}, "additionalProperties": False}},
            {"name": "sell_auction_resources", "description": "In an open resource auction seller session, scan prices and sell optimized resource lots.",
             "parameters": {"type": "object", "properties": {}, "additionalProperties": False}},
            {"name": "scan_auction_prices", "description": "Scan resource auction prices without listing any items.",
             "parameters": {"type": "object", "properties": {}, "additionalProperties": False}},
            {"name": "inspect_active_quests", "description": "Read local plans, prerequisites and preparation gaps for active quests.",
             "parameters": {"type": "object", "properties": {}, "additionalProperties": False}},
            {"name": "get_active_quest_guide", "description": "Load the human-written walkthrough for an active quest for the next planning step.",
             "parameters": {"type": "object", "properties": {"quest_id": {"type": "integer"}},
                            "required": ["quest_id"], "additionalProperties": False}},
            {"name": "start_farming_subgoal", "description": "Gather a specific item until the inventory contains the requested total, then return to the current goal.",
             "parameters": {"type": "object", "properties": {"item_id": {"type": "integer"}, "quantity": {"type": "integer"}, "region": {"type": "string"}},
                            "required": ["item_id", "quantity"], "additionalProperties": False}},
            {"name": "start_hunting_subgoal", "description": "Fight monsters until a required item drops, then resume the quest. Provide the item ID, target total, region, any required equipped weapon UID, and a monster name when the guide identifies the source.",
             "parameters": {"type": "object", "properties": {"item_id": {"type": "integer"}, "quantity": {"type": "integer"}, "region": {"type": "string"}, "monster": {"type": "string"}, "required_weapon_uid": {"type": "integer"}},
                            "required": ["item_id", "quantity"], "additionalProperties": False}},
            {"name": "use_inventory_item", "description": "Use one current inventory object by its live object UID.",
             "parameters": {"type": "object", "properties": {"object_uid": {"type": "integer"}},
                            "required": ["object_uid"], "additionalProperties": False}},
            {"name": "equip_inventory_item", "description": "Equip the exact live object UID. Omit position for items with a known unique slot, including companions.",
             "parameters": {"type": "object", "properties": {"object_uid": {"type": "integer"}, "position": {"type": "integer"}},
                            "required": ["object_uid"], "additionalProperties": False}},
            {"name": "cast_spell", "description": "Cast an available spell in the current player turn.",
             "parameters": {"type": "object", "properties": {"spell_id": {"type": "integer"}, "cell": {"type": "integer"}},
                            "required": ["spell_id", "cell"], "additionalProperties": False}},
            {"name": "end_turn", "description": "End the current player turn.",
             "parameters": {"type": "object", "properties": {}, "additionalProperties": False}},
        ]

    def validate(self, intent: WorldIntent) -> WorldIntent:
        if intent.action in {"observe_world", "wait_for_update", "finish_goal"}:
            return intent
        if intent.action in {"go_to_resource_auction", "sell_auction_resources", "scan_auction_prices"}:
            if self.state.map_id is None or self.state.fight_phase != "out_of_fight":
                raise ValueError("auction actions require a confirmed map outside combat")
            return intent
        if intent.action == "talk_to_npc":
            # A dialogue is already an authoritative interaction state.  Do
            # not let a planner turn it into another click on the NPC behind
            # the modal; that was the source of the repeated Ternette loop.
            if self.state.dialog is not None:
                raise ValueError("cannot open another NPC dialogue while a dialogue is already active")
            ident = int(intent.args.get("entity_id", 0))
            actor = self.state.actors.get(ident)
            npc_id = (actor.metadata if actor else {}).get("npc_id")
            if actor is None or actor.kind != "npc" or not actor.alive or npc_id is None or self.state.map_id is None:
                raise ValueError("NPC is not a current protocol-identified dialogue target")
            return WorldIntent(intent.action, {**intent.args, "entity_id": ident}, intent.reason)
        elif intent.action == "attack_monster_group":
            actor = self.state.actors.get(int(intent.args.get("entity_id", 0)))
            if actor is None or actor.kind != "monster_group" or not actor.alive or self.state.fight_phase != "out_of_fight":
                raise ValueError("target is not a live monster group on the current map")
        elif intent.action == "choose_dialogue_reply":
            current = (self.state._agent_dialog() or {}).get("current", {})
            replies = {option.get("reply_id") for option in current.get("options", ())}
            if int(intent.args.get("reply_id", -1)) not in replies:
                raise ValueError("reply is not available in the current dialogue stage")
        elif intent.action == "leave_dialogue":
            if self.state.dialog is None:
                raise ValueError("there is no current dialogue")
        elif intent.action == "use_interactive":
            item = self.state.interactives.get(int(intent.args.get("element_id", 0)))
            instances = item.details.get("skill_instances", ()) if item else ()
            if item is None or item.available is False or not any(x.get("skill_instance_uid") is not None for x in instances):
                raise InteractiveSkillUnavailable("interactive has no enabled protocol skill instance")
        elif intent.action == "navigate_to_map":
            target = int(intent.args.get("map_id", 0))
            if self.state.map_id is None:
                raise ValueError("current map ID is not protocol-confirmed")
            if target <= 0:
                raise ValueError("navigation target map ID is missing or not protocol-confirmed")
            if target == self.state.map_id and intent.args.get("target_zone_id") is None:
                raise ValueError("already on requested map")
            if intent.args.get("target_zone_id") is not None and int(intent.args["target_zone_id"]) <= 0:
                raise ValueError("target zone ID must be positive")
        elif intent.action == "inspect_active_quests":
            pass
        elif intent.action == "get_active_quest_guide":
            quest_id = int(intent.args.get("quest_id", -1))
            active = {int(quest.get("quest_id")) for quest in self.state.quests.get("active", ())
                      if quest.get("quest_id") is not None}
            if quest_id not in active:
                raise ValueError("quest is not active in the current protocol state")
        elif intent.action in {"start_farming_subgoal", "start_hunting_subgoal"}:
            item_id, quantity = intent.args.get("item_id"), intent.args.get("quantity")
            if not isinstance(item_id, int) or isinstance(item_id, bool) or item_id <= 0:
                raise ValueError("farming subgoal requires a valid item ID")
            if not isinstance(quantity, int) or isinstance(quantity, bool) or quantity <= 0:
                raise ValueError("farming subgoal requires a positive total quantity")
            required_weapon = intent.args.get("required_weapon_uid")
            monster = intent.args.get("monster")
            if intent.action == "start_hunting_subgoal" and monster is not None and (not isinstance(monster, str) or not monster.strip() or len(monster) > 100):
                raise ValueError("hunting monster must be a non-empty name")
            if intent.action == "start_hunting_subgoal" and required_weapon is not None:
                if not isinstance(required_weapon, int) or isinstance(required_weapon, bool) or not any(
                        item.get("uid") == required_weapon and item.get("position") == 1
                        for item in self.state.inventory.get("objects", ())):
                    raise ValueError("the required hunting weapon is not equipped")
        elif intent.action == "use_inventory_item":
            uid = int(intent.args.get("object_uid", -1))
            if not any(item.get("uid") == uid for item in self.state.inventory.get("objects", ())):
                raise ValueError("object UID is not present in the current inventory")
        elif intent.action == "equip_inventory_item":
            from .equipment_review import COMPANION_ITEM_TYPE, COMPANION_SLOT, TYPE_SLOT

            if self.state.fight_phase != "out_of_fight":
                raise ValueError("equipment can only be changed outside a fight")
            uid = int(intent.args.get("object_uid", -1))
            item = next((row for row in self.state.inventory.get("objects", ()) if row.get("uid") == uid), None)
            if item is None:
                raise ValueError("equipment object UID is not an item in the live bag")
            item_type = item.get("type_id")
            known_slot = COMPANION_SLOT if item_type == COMPANION_ITEM_TYPE else TYPE_SLOT.get(item_type)
            raw_position = intent.args.get("position")
            if raw_position is None:
                if known_slot is None:
                    raise ValueError("equipment position must be specified for this item type")
                raw_position = known_slot
            if isinstance(raw_position, str) and not raw_position.isdecimal():
                from ..textnorm import norm
                aliases = {"weapon": 1, "arme": 1, "amulet": 0, "amulette": 0, "belt": 3, "ceinture": 3,
                           "boots": 5, "bottes": 5, "hat": 6, "chapeau": 6, "cape": 7, "shield": 15, "bouclier": 15,
                           "companion": COMPANION_SLOT, "compagnon": COMPANION_SLOT}
                key = norm(raw_position).strip()
                if key not in aliases:
                    raise ValueError(f"unknown equipment position {raw_position!r}")
                raw_position = aliases[key]
            position = int(raw_position)
            if position not in set(range(0, 17)) | set(range(20, 41)):
                raise ValueError("inventory position is not a valid equipment position")
            if known_slot is not None and position != known_slot:
                raise ValueError("requested equipment position does not match the live item type")
            if position == COMPANION_SLOT and item_type != COMPANION_ITEM_TYPE:
                raise ValueError("the companion slot requires a companion sign")
            if item.get("position") not in {63, position}:
                raise ValueError("equipment object UID is not an item in the live bag")
            return WorldIntent(intent.action, {**intent.args, "object_uid": uid, "position": position}, intent.reason)
        elif intent.action == "cast_spell":
            spell_id, cell = int(intent.args.get("spell_id", -1)), int(intent.args.get("cell", -1))
            spell = next((spell for spell in self.state.spells if spell.get("spell_id") == spell_id), None)
            if self.state.fight_phase != "turn" or spell is None or spell.get("available") is False or cell not in self.state.cells:
                raise ValueError("spell/cell is not valid for the current fight turn")
            caster = self.state.character.get("cell")
            if caster is None and self.state.character.get("entity_id") is not None:
                actor = self.state.actors.get(int(self.state.character["entity_id"]))
                caster = actor.cell if actor else None
            lo, hi = spell.get("min_range"), spell.get("range")
            if caster is not None and (lo is not None or hi is not None):
                grid = Grid()
                distance = grid.distance(int(caster), cell)
                if (lo is not None and distance < int(lo)) or (hi is not None and distance > int(hi)):
                    raise ValueError(f"target cell is outside known spell range ({distance}, expected {lo or 0}–{hi or '∞'})")
                if spell.get("cast_in_line") and not grid.in_line(int(caster), cell):
                    raise ValueError("spell must be cast in a straight line")
                if spell.get("requires_los"):
                    blockers = {cell_id for cell_id, state_cell in self.state.cells.items() if state_cell.obstacle}
                    if not grid.has_los(int(caster), cell, blockers):
                        raise ValueError("spell target has no known line of sight")
        elif intent.action == "end_turn":
            if self.state.fight_phase != "turn":
                raise ValueError("cannot end turn outside a current fight turn")
        else:
            raise ValueError(f"unsupported world action: {intent.action}")
        return intent

    def game_intent(self, intent: WorldIntent) -> GameIntent | None:
        """Translate a validated proposal to the transport's narrow wire API."""
        intent = self.validate(intent)
        if intent.action in {"observe_world", "wait_for_update", "finish_goal", "go_to_resource_auction", "sell_auction_resources", "scan_auction_prices"}:
            return None
        if intent.action == "talk_to_npc":
            actor = self.state.actors[int(intent.args["entity_id"])]
            return GameIntent("npc_action", {"npc_id": int(actor.metadata["npc_id"]), "npc_action_id": 3,
                                               "npc_map_id": int(self.state.map_id)})
        if intent.action == "attack_monster_group":
            return GameIntent("attack_monster", {"monster_group_id": int(intent.args["entity_id"])})
        if intent.action == "choose_dialogue_reply":
            return GameIntent("npc_dialog_reply", {"reply_id": int(intent.args["reply_id"])})
        if intent.action == "leave_dialogue":
            return GameIntent("dialog_leave", {})
        if intent.action == "use_interactive":
            item = self.state.interactives[int(intent.args["element_id"])]
            skill = next(x for x in item.details["skill_instances"] if x.get("skill_instance_uid") is not None)
            return GameIntent("interactive_use", {"element_id": item.id, "skill_instance_uid": int(skill["skill_instance_uid"])})
        if intent.action == "navigate_to_map":
            # The Hub expands this high-level request against its installed
            # world graph; it has no single wire request of its own.
            return None
        if intent.action in {"inspect_active_quests", "get_active_quest_guide", "start_farming_subgoal", "start_hunting_subgoal"}:
            return None
        if intent.action == "use_inventory_item":
            return GameIntent("object_use", {"object_uid": int(intent.args["object_uid"])})
        if intent.action == "equip_inventory_item":
            return GameIntent("object_set_position", {"object_uid": int(intent.args["object_uid"]),
                                                        "position": int(intent.args["position"]), "quantity": 1})
        if intent.action == "cast_spell":
            return GameIntent("fight_cast", {"spell_id": int(intent.args["spell_id"]), "cell": int(intent.args["cell"])})
        if intent.action == "end_turn":
            return GameIntent("fight_turn_finish", {})
        raise AssertionError(f"validated but untranslatable intent: {intent.action}")


class LocalWorldOrchestrator:
    def __init__(self, llm: LLMClient | SharedLLMCoordinator, account_id: int = 0):
        """Create an account-scoped planner.

        Supplying ``SharedLLMCoordinator`` keeps a single local model loaded
        while retaining account-separated prompts.  A raw client remains
        supported for the single-account/dev path.
        """
        self.llm = llm
        self.account_id = int(account_id)

    async def propose(self, state: WorldState, goal: str, knowledge: dict[str, Any] | None = None) -> tuple[WorldIntent, dict[str, Any], str]:
        tools = WorldToolRegistry(state)
        # A 4B local model does not need packet-adjacent detail to choose one
        # action.  Sending all 560 terrain cells, raw actor blobs, full spell
        # effects and duplicated interactive metadata made first decisions slow
        # enough to hit the dashboard's timeout.  Execution still validates
        # the answer against ``state`` above; this is only the reasoning view.
        planner_state = self._planner_state(state)
        # A quest kill names a monster template, while role-play actors can
        # be NPCs or groups. A real group ID alone does not establish that it
        # contains the quest target. Keep the protocol IDs for validation.
        local_kill_ids = set()
        focus = (knowledge or {}).get("quest_focus") or {}
        focused_objective = focus.get("objective") or {}
        plans = ((knowledge or {}).get("quest_plan") or {}).get("active_quest_plans") or ()
        if focused_objective:
            plans = [{"objectives": [focused_objective]}]
        for quest in plans:
            for objective in quest.get("objectives") or ():
                ident = (objective.get("parameters") or {}).get("parameter0")
                if (objective.get("type_id") in (6, 14) and objective.get("protocol_observed") is True
                        and not objective.get("reached") and objective.get("map_id") == state.map_id
                        and type(ident) is int and ident > 0):
                    local_kill_ids.add(ident)
        guide_data = (knowledge or {}).get("loaded_quest_guide") or {}
        guide_sections = ((guide_data.get("guide") or {}).get("sections") or []) + ((guide_data.get("supplemental") or {}).get("sections") or [])
        guide_text = " ".join(str(section).casefold() for section in guide_sections)
        if guide_text:
            inventory = state._agent_inventory()
            items = inventory.get("items", [])
            relevant = [item for item in items if len(str(item.get("name") or "")) >= 4
                        and str(item["name"]).casefold() in guide_text]
            rest = [item for item in items if item not in relevant]
            planner_state["inventory"] = {**inventory, "items": (relevant + rest)[:24]}
        action_options = [{"action": item["name"], "args": list(item["parameters"].get("properties", {})),
                           **({"required": item["parameters"].get("required", []), "purpose": item["description"]}
                              if item["name"] in {"start_farming_subgoal", "start_hunting_subgoal"} else {})}
                          for item in tools.schema()]
        navigation_targets = (knowledge or {}).get("navigation_targets")
        excluded_npcs = set((knowledge or {}).get("excluded_npcs") or ())
        allow_finish = (knowledge or {}).get("allow_finish", True)
        if not allow_finish:
            action_options = [option for option in action_options if option["action"] != "finish_goal"]
        if navigation_targets == []:
            action_options = [option for option in action_options if option["action"] != "navigate_to_map"]
        elif navigation_targets is not None:
            for option in action_options:
                if option["action"] == "navigate_to_map":
                    option["allowed_map_ids"] = navigation_targets
        # Expose typed live handles: a quest opponent may be an NPC whose
        # conversation starts combat, not a role-play monster group.
        target_handles = {kind: [{"entity_id": actor.id, "name": actor.name, "cell": actor.cell}
                                 for actor in state.actors.values() if actor.alive and actor.kind == kind
                                 and (kind != "npc" or actor.metadata.get("npc_id") is not None and actor.id not in excluded_npcs)]
                          for kind in ("npc", "monster_group")}
        encounter = focus.get("encounter") or {}
        if encounter:
            local_kill_ids = set(encounter["monster_ids"]) if encounter.get("method") == "attack" else set()
        generic_quest_objective = focused_objective.get("type_id") == 0
        acquisition = (knowledge or {}).get("quest_preparation_phase") or {}
        restrict_quest_combat = bool(encounter or (generic_quest_objective and not acquisition))
        encounter_npcs = None
        allowed_packs = set()
        if restrict_quest_combat:
            allowed_packs = {actor.id for actor in state.actors.values()
                             if actor.kind == "monster_group" and actor.alive and actor.cell is not None
                             and any(member.get("monster_id") in local_kill_ids
                                     for member in actor.metadata.get("members") or ())}
            target_handles["monster_group"] = [pack for pack in target_handles["monster_group"]
                                               if pack["entity_id"] in allowed_packs]
            blocked_actions = {"start_hunting_subgoal"} if encounter.get("method") != "attack" else set()
            if encounter.get("method") == "dialogue":
                from ..textnorm import norm

                encounter_npcs = {npc["entity_id"] for npc in target_handles["npc"]
                                  if norm(npc.get("name") or "") == norm(encounter["monster"])}
                target_handles["npc"] = [npc for npc in target_handles["npc"] if npc["entity_id"] in encounter_npcs]
                blocked_actions.add("start_farming_subgoal")
                if not encounter_npcs:
                    blocked_actions.add("talk_to_npc")
            if not allowed_packs:
                blocked_actions.add("attack_monster_group")
            action_options = [option for option in action_options if option["action"] not in blocked_actions]
        if excluded_npcs:
            planner_state["actors"] = [actor for actor in planner_state.get("actors") or ()
                                       if actor.get("kind") != "npc" or actor.get("entity_id") not in excluded_npcs]
            planner_state["affordances"] = [entry for entry in planner_state.get("affordances") or ()
                                            if entry.get("entity_id") not in excluded_npcs]
            planner_state["live_targets"] = target_handles
            if not target_handles["npc"]:
                action_options = [option for option in action_options if option["action"] != "talk_to_npc"]
        scripted_dialogues = []
        if (focused_objective.get("type_id") == 0 and focused_objective.get("map_id") == state.map_id
                and state.coords and guide_sections):
            from .guide_actions import local_guide_dialogues

            scripted_dialogues = local_guide_dialogues(guide_sections, tuple(state.coords),
                {item["entity_id"]: item["name"] for item in target_handles["npc"] if item.get("name")})
        from ..textnorm import norm
        target_name = (focused_objective.get("parameter_labels") or {}).get("parameter0")
        matching_npcs = [actor for actor in target_handles["npc"] if target_name and actor.get("name")
                         and norm(actor["name"]) == norm(str(target_name))]
        matching_groups = [{"entity_id": actor.id, "cell": actor.cell,
                            "members": [{"monster_id": m.get("monster_id"), "name": m.get("name")}
                                        for m in actor.metadata.get("members", ())]}
                           for actor in state.actors.values() if actor.alive and actor.kind == "monster_group"
                           and any(m.get("monster_id") in local_kill_ids for m in actor.metadata.get("members", ()))]
        planner_state["quest_target_evidence"] = {"objective": focused_objective or None,
            "matching_npcs_by_name": matching_npcs, "matching_groups_by_monster_id": matching_groups}
        target_rules = ("Choose talk_to_npc only with an entity_id from live_targets.npc; "
                        "choose attack_monster_group only with an entity_id from live_targets.monster_group. "
                        "An enemy named in a combat objective can be an NPC: consult the guide and talk "
                        "to them when dialogue or a challenge starts the fight. Never substitute one kind for another.")
        if navigation_targets == []:
            target_rules += (" There is no verified off-map destination. Resolve the current scene using "
                             "dialogue, live targets and the guide. Never propose navigate_to_map.")
        elif navigation_targets is not None:
            target_rules += " A navigation intent must use one of the listed allowed_map_ids."
        if restrict_quest_combat:
            target_rules += (" For this quest use attack_monster_group only with a pack in live_targets.monster_group. "
                             "When the guide starts a fight by dialogue, find and speak to that NPC first.")
        if scripted_dialogues:
            target_rules += (" The current objective has a guide-backed local dialogue. Ordinary monster packs do not "
                             "verify that objective. The relevant NPC IDs and quoted instructions are "
                             + json.dumps(scripted_dialogues, ensure_ascii=False))
        starter_evidence = (knowledge or {}).get("quest_starter_evidence") or {}
        if starter_evidence:
            target_rules += (" This quest is not accepted yet. Follow the first acceptance step in "
                             "quest_starter_evidence before later guide steps. The live NPC name is authoritative; "
                             "never rename a live entity to match a person in the guide. "
                             + json.dumps(starter_evidence, ensure_ascii=False))
        planner_state["live_targets"] = target_handles
        prompt = (
            "You are the Dofus local world planner. Inspect the canonical state and propose exactly "
            "one safe intent. Do not invent cells or entities. The state below is the complete "
            "actionable protocol view: use it directly. First state a short reason grounded in the live facts and guide, "
            "then give the action, args and a "
            "short user-facing narration of what you observed, decided, or just accomplished. "
            "An empty active-quest list is normal when starting a questline: if the goal is to start "
            "Incarnam quests, do NOT choose inspect_active_quests or stop solely for that reason. "
            "Use confirmed quest progress and prior dialogue outcomes to find the next unfinished instruction in the guide. "
            "Use live actors, their current replies and observed UI to choose the action for that instruction. "
            "Do not repeat equipment already worn or talk to an unrelated NPC. "
            "Only wait when there is no safe visible action. " + target_rules + "\n"
            f"Goal: {goal}\nState: {json.dumps(planner_state, ensure_ascii=False, separators=(',', ':'))}\n"
            f"Quest, success and guide knowledge: {json.dumps(knowledge or {}, ensure_ascii=False, separators=(',', ':'))}\n"
            f"Allowed actions: {json.dumps(action_options, ensure_ascii=False, separators=(',', ':'))}"
        )
        if len(prompt) > 7000 and (knowledge or {}).get("loaded_quest_guide"):
            compact = self._compact_retry_context(planner_state, knowledge or {})
            prompt = (
                "Choose one action using the live facts and quest guide. When travelling to guide coordinates, "
                "use the corresponding verified_guide_destinations map_id; never invent a map ID. "
                "Return a JSON object starting with a short reason grounded in the live facts and guide, "
                "then give action, args and narration. Use quest_progress and quest_dialogue_history to skip "
                "completed instructions and failed branches. " + target_rules + "\n"
                f"Goal: {goal}\nContext: {json.dumps(compact, ensure_ascii=False, separators=(',', ':'))}\n"
                f"Allowed actions: {json.dumps(action_options, ensure_ascii=False, separators=(',', ':'))}"
            )
        action_schema = ({"enum": [option["action"] for option in action_options]}
                         if navigation_targets is not None or excluded_npcs or not allow_finish else {"type": "string"})
        schema = {
            "type": "object", "properties": {"reason": {"type": "string", "minLength": 1},
                                                 "action": action_schema, "args": {"type": "object"},
                                                 "narration": {"type": "string"}},
            "required": ["reason", "action", "args"], "additionalProperties": False}
        def valid_response(data: Any) -> dict[str, Any]:
            # Ollama's JSON mode guarantees parseable JSON, not that every
            # required key survived a short generation.  Validate here so the
            # client's built-in retry repairs a partial answer instead of
            # leaking a bare KeyError("action") into the agent conversation.
            if not isinstance(data, dict):
                raise ValueError("planner response must be an object")
            if not isinstance(data.get("action"), str) or not data["action"].strip():
                raise ValueError("planner response needs a non-empty action")
            if not isinstance(data.get("args"), dict):
                raise ValueError("planner response needs an args object")
            if not allow_finish and data["action"] == "finish_goal":
                raise ValueError("quest completion must be confirmed by Dofus; choose the next action")
            if restrict_quest_combat:
                if (data["action"] == "attack_monster_group"
                        and str(data["args"].get("entity_id")) not in {str(ident) for ident in allowed_packs}):
                    if scripted_dialogues:
                        raise ValueError("the current objective has a guide-backed NPC interaction; a normal pack is not a verified target")
                    raise ValueError("this pack has no verified role in the current quest encounter")
                if (data["action"] == "start_hunting_subgoal" and encounter.get("method") != "attack"
                        or data["action"] == "start_farming_subgoal" and encounter_npcs is not None):
                    raise ValueError("the current objective has no verified open-world hunting source")
                if (data["action"] == "talk_to_npc" and encounter_npcs is not None
                        and str(data["args"].get("entity_id")) not in {str(ident) for ident in encounter_npcs}):
                    raise ValueError("that NPC is not the encounter starter named by the guide")
            options = (knowledge or {}).get("item_acquisition_options") or ()
            for entry in options:
                if (data["action"] == "start_farming_subgoal"
                        and str(data["args"].get("item_id")) == str(entry["item_id"])
                        and not any(source["kind"] in {"gather", "monster_drop"} and not source.get("failed")
                                    for source in entry["sources"])):
                    raise ValueError(f"{entry['resource']} has no gathering or monster-drop source; use its other acquisition options")
                if (data["action"] == "start_hunting_subgoal"
                        and str(data["args"].get("item_id")) == str(entry["item_id"])
                        and not any(source["kind"] == "monster_drop" and not source.get("failed")
                                    for source in entry["sources"])):
                    raise ValueError(f"{entry['resource']} has no known monster-drop source")
            if data["action"] == "navigate_to_map" and "target_zone_id" in data["args"]:
                raise ValueError("navigation zones are resolved from graph data, not inferred by the model")
            if (data["action"] == "navigate_to_map" and navigation_targets is not None
                    and data["args"].get("map_id") not in navigation_targets):
                raise ValueError("select a different action; that map is not an allowed destination")
            if (data["action"] == "talk_to_npc" and
                    str(data["args"].get("entity_id")) in {str(ident) for ident in excluded_npcs}):
                raise ValueError("that conversation already ran without advancing this objective")
            if (starter_evidence.get("kind") == "interactive" and data["action"] == "talk_to_npc"):
                raise ValueError("the guide's first acceptance action is an object, not an NPC; use the live interactives or inspect the screen")
            if (starter_evidence.get("kind") == "npc" and data["action"] == "use_interactive"):
                raise ValueError("the guide's first acceptance action is an NPC, not an object")
            # Validate handles while the model's structured-response retry is
            # still available. Labels from OCR are not protocol IDs, and a
            # malformed or stale proposal must never reach the executor.
            tools.validate(WorldIntent(data["action"], dict(data["args"]), str(data.get("reason", ""))))
            if data["action"] == "attack_monster_group" and local_kill_ids:
                actor = state.actors[int(data["args"]["entity_id"])]
                members = {member.get("monster_id") for member in actor.metadata.get("members", ())}
                if not members.intersection(local_kill_ids):
                    raise ValueError("this group does not contain a current local quest target; check the guide and NPCs")
            if data["action"] == "attack_monster_group" and scripted_dialogues:
                raise ValueError("the current objective has a guide-backed NPC interaction; a normal pack is not a verified target")
            return data
        async def ask(text: str):
            if isinstance(self.llm, SharedLLMCoordinator):
                return await self.llm.chat_json(self.account_id, text, schema=schema, validate=valid_response, max_tokens=384)
            return await self.llm.chat_json(text, schema=schema, validate=valid_response, max_tokens=384)
        try:
            response = await ask(prompt)
        except LLMError as exc:
            if navigation_targets is not None or excluded_npcs or not str(exc).startswith("no valid JSON after"):
                raise
            # A 2k-context model can fail to produce an action when the
            # guide, quest plan and inventory are repeated in a long prompt.
            # Retry with the live decision facts and relevant guide passages.
            compact = self._compact_retry_context(planner_state, knowledge or {})
            retry_prompt = (
                "Choose one action from the listed actions using only the live facts and guide. "
                "Return an object starting with a short reason, followed by a non-empty action and an args object. "
                "Completed quest objectives are not the current objective. " + target_rules + "\n"
                f"The previous proposal was rejected: {exc}. Use a valid handle of the correct type.\n"
                f"Goal: {goal}\nContext: {json.dumps(compact, ensure_ascii=False, separators=(',', ':'))}\n"
                f"Allowed actions: {json.dumps(action_options, ensure_ascii=False, separators=(',', ':'))}"
            )
            response = await ask(retry_prompt)
        data = response.data
        try:
            intent = tools.validate(WorldIntent(str(data["action"]), dict(data.get("args", {})), str(data.get("reason", ""))))
        except (TypeError, ValueError) as exc:
            # Repair a model-generated invalid handle/slot against the same
            # observed state; never send the invalid proposal to the game.
            compact = self._compact_retry_context(planner_state, knowledge or {})
            retry_prompt = (
                "Your proposed action was rejected before any game input: " + str(exc) + ". "
                "Choose a valid action using only handles and choices in the current live state. "
                "Text labels are not numeric IDs. Follow the current objective and guide, and avoid "
                "repeating actions that did not advance it. "
                "Return JSON with action, args and reason.\n"
                f"Goal: {goal}\nContext: {json.dumps(compact, ensure_ascii=False, separators=(',', ':'))}\n"
                f"Allowed actions: {json.dumps(action_options, ensure_ascii=False, separators=(',', ':'))}"
            )
            response = await ask(retry_prompt)
            data = response.data
            intent = tools.validate(WorldIntent(str(data["action"]), dict(data.get("args", {})), str(data.get("reason", ""))))
        return intent, response.timings.as_dict(), str(data.get("narration") or data.get("reason") or "")

    @staticmethod
    def _compact_retry_context(state: dict[str, Any], knowledge: dict[str, Any]) -> dict[str, Any]:
        quests = []
        for quest in (state.get("quests") or {}).get("active", ()):
            objectives = [item for item in quest.get("objectives") or () if not item.get("reached")]
            quests.append({"quest_id": quest.get("quest_id"), "name": quest.get("name"),
                           "objectives": objectives[:4]})
        prepared = knowledge.get("loaded_quest_guide") or {}
        guide = prepared.get("guide") or {}
        detailed = prepared.get("supplemental") or {}
        sections = [str(item) for item in (detailed.get("sections") or []) + (guide.get("sections") or []) if isinstance(item, str)]
        phase = knowledge.get("quest_preparation_phase") or {}
        terms = [str(item.get("resource") or item.get("name") or "").casefold() for item in phase.get("requirements") or () if int(item.get("missing") or 0) > 0]
        # Preserve the current map's guide passage ahead of incidental NPCs.
        coords = (state.get("map") or {}).get("coords")
        local = []
        if isinstance(coords, (list, tuple)) and len(coords) == 2 and all(isinstance(v, int) for v in coords):
            pattern = re.compile(r"\[\s*" + re.escape(str(coords[0])) + r"\s*,\s*" + re.escape(str(coords[1])) + r"\s*\]")
            for index, item in enumerate(sections):
                if not pattern.search(item):
                    continue
                local.append(item)
                for following in sections[index + 1:]:
                    if re.search(r"\[\s*-?\d+\s*,\s*-?\d+\s*\]", following):
                        break
                    local.append(following)
        excerpt = (guide_preparation_excerpt(sections, phase.get("requirements") or ())
                   if terms else "\n".join(local or sections)[:2200])
        return {"map": state.get("map"), "character": state.get("character"),
                "fight": state.get("fight"), "dialog": state.get("dialog"),
                "active_quests": quests[:4], "guide_excerpt": excerpt,
                "enabled_interactives": (state.get("enabled_interactives") or ())[:8],
                "actors": (state.get("actors") or ())[:10], "live_targets": state.get("live_targets"),
                "quest_target_evidence": state.get("quest_target_evidence"),
                "quest_focus": knowledge.get("quest_focus"),
                "quest_progress": knowledge.get("quest_progress"),
                "quest_dialogue_history": knowledge.get("quest_dialogue_history"),
                "quest_starter_evidence": knowledge.get("quest_starter_evidence"),
                "inventory": {**(state.get("inventory") or {}),
                              "items": ((state.get("inventory") or {}).get("items") or [])[:12]},
                "latest_fight_reward": knowledge.get("latest_fight_reward"),
                "current_job": knowledge.get("current_job"),
                "recent_job_results": (knowledge.get("recent_job_results") or [])[-3:],
                "quest_preparation_phase": phase or None,
                "item_acquisition_options": knowledge.get("item_acquisition_options"),
                "craft_queue": knowledge.get("craft_queue"),
                "observed_ingredient_sources": knowledge.get("observed_ingredient_sources"),
                "monster_habitats": knowledge.get("monster_habitats"),
                "client_ui_observation": knowledge.get("client_ui_observation"),
                "verified_guide_destinations": knowledge.get("verified_guide_destinations"),
                "guide_url": detailed.get("url") or guide.get("url"),
                "planned_quest_guides": [{key: item.get(key) for key in ("quest_id", "name", "available", "preparation")}
                                         for item in (knowledge.get("planned_quest_guides") or ())[:20]],
                "guide_preparation": knowledge.get("guide_preparation")}

    @staticmethod
    def _planner_state(state: WorldState) -> dict[str, Any]:
        """Small, current-fact view for one-step local planning."""
        actors = []
        for actor in state.actors.values():
            if not actor.alive or actor.kind not in {"npc", "monster_group", "monster", "player", "summon"}:
                continue
            entry = {"entity_id": actor.id, "kind": actor.kind, "name": actor.name,
                     "cell": actor.cell, "level": actor.level, "team": actor.team}
            if actor.kind == "monster_group":
                entry["members"] = [{key: member.get(key) for key in ("name", "level", "monster_id")}
                                    for member in actor.metadata.get("members", ())]
            actors.append(entry)
        interactives = []
        for item in state.interactives.values():
            instances = item.details.get("skill_instances", ())
            if item.cell is None or item.available is False or not any(entry.get("skill_instance_uid") is not None for entry in instances):
                continue
            interactives.append({"element_id": item.id, "cell": item.cell, "name": item.name,
                                 "resource": item.details.get("resource_name"), "job": item.details.get("job_name"),
                                 "resource_id": item.details.get("resource_id"), "skills": item.skills,
                                 "skill_actions": item.details.get("skill_actions") or [],
                                 "level_min": item.details.get("level_min")})
        # Unnamed quest interactives must not disappear behind a large list
        # of harvest nodes in the local model's bounded context.
        interactives.sort(key=lambda item: (item.get("resource_id") is not None, item["element_id"]))
        inventory = state._agent_inventory()
        inventory["items"] = inventory.get("items", [])[:24]
        spells = [{key: spell.get(key) for key in ("spell_id", "name", "available", "ap_cost", "min_range", "range", "slot")}
                  for spell in state._agent_spells()]
        affordances = []
        enabled_ids = {item["element_id"] for item in interactives}
        for item in state.affordances():
            if item.get("kind") == "use" and item.get("element_id") not in enabled_ids:
                continue
            affordances.append({key: item.get(key) for key in ("kind", "entity_id", "element_id", "reply_id", "cell", "label", "total_level", "xp")
                                if item.get(key) is not None})
            if len(affordances) == 24:
                break
        return {
            "map": {"map_id": state.map_id, "coords": list(state.coords) if state.coords else None,
                    "subarea_id": state.subarea_id},
            "character": {key: state.character.get(key) for key in ("name", "level", "cell", "hp", "hp_max", "pa", "pm")},
            "fight": {"phase": state.fight_phase, "turn": state.fight_turn, "actor_id": state.fight_actor_id,
                      "placement_cells": sorted(state.legal_placement_cells)} if state.fight_phase != "out_of_fight" else None,
            "actors": actors[:20], "enabled_interactives": interactives[:16], "affordances": affordances,
            "inventory": inventory, "spells": spells, "quests": state._agent_quests(), "dialog": state._agent_dialog(), "craft": state.craft,
        }
