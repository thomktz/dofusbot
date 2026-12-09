"""AstraBot's static workshop map references; always verify on arrival.

Source: DBDofusUnity/dofus_unity_reader/game_constants/skill.py,
MAP_IDS_BY_SKILL. These are reference locations, not live observations.
"""

WORKSHOP_MAPS_BY_SKILL: dict[int, tuple[int, ...]] = {
    101: (217063430, 192940034),  # saw
    23: (217057284, 192937988),   # potions
    48: (217061380, 192939010),   # polish
    32: (217060356, 192939010),   # smelt
    47: (217061382, 192939008),   # mill
    27: (217061382, 192939008),   # bake
    135: (217062406, 192937984),  # fish
    134: (192937994,),            # meat
}
