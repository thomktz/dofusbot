import asyncio
import json
from types import SimpleNamespace

import numpy as np
from PIL import Image

from dofus_brain.server import Hub


def test_failure_screenshot_saves_pixels_and_action_context(tmp_path):
    async def scenario():
        hub = object.__new__(Hub)
        frame = SimpleNamespace(image=np.full((8, 12, 3), 127, dtype=np.uint8), scale=2)
        hub.agent = SimpleNamespace(ctl=SimpleNamespace(capture=lambda: frame))
        hub._profile_processes = {}
        hub._active_profile_id = None
        hub._debug_dump_dir = tmp_path
        hub._selected_result = lambda: {"map_id": 123, "character": {"cell": 42}}
        logs = []
        hub.bus = SimpleNamespace(log=lambda *args: logs.append(args))
        await hub._save_failure_screenshot("attack_monster_group", "not confirmed", expected={"group_id": -5})
        image, = tmp_path.glob("*.png")
        info, = tmp_path.glob("*.json")
        assert Image.open(image).size == (12, 8)
        data = json.loads(info.read_text())
        assert (data["action"], data["map_id"], data["character_cell"]) == ("attack_monster_group", 123, 42)
        assert data["expected"]["group_id"] == -5 and data["image"] == image.name
    asyncio.run(scenario())
