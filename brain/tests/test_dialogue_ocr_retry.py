import asyncio
from types import SimpleNamespace

import numpy as np
import pytest

import dofus_brain.server as server
from dofus_brain.server import Hub


@pytest.mark.parametrize("scale,enlargements", [(1, [2, 1]), (2, [1, 2])])
def test_dialogue_retries_same_area_when_first_frame_has_no_match(monkeypatch, scale, enlargements):
    async def run():
        hub = object.__new__(Hub)
        hub._active_profile_id = "cra1"
        hub._profile_processes = {}
        hub._managed_socket_ready = lambda: False
        hub._require_live_native_ui = lambda: None
        frame = SimpleNamespace(image=np.zeros((100, 100, 3), dtype=np.uint8), scale=scale)
        hub.agent = SimpleNamespace(ctl=SimpleNamespace(capture=lambda: frame),
                                    perceiver=SimpleNamespace(ocr=object(), regions=object()))
        hub._dialog_ocr_key = lambda frame: "size"
        hub._dialog_ocr_areas = {"size": [[0, 0], [1, 0], [1, 1], [0, 1]]}
        hub._dialog_ocr_status = {}
        hub.broadcast = lambda *args: None
        hub.bus = SimpleNamespace(log=lambda *args: None)
        hub._selected_result = lambda: {"dialog": {"current": {"message_id": 5, "options": [
            {"reply_id": 7, "text": "Dire que vous avez terminé."}]}}}
        calls, clicks = [], []
        def locate(*args, **kwargs):
            calls.append(args[-1])
            return None if len(calls) == 1 else (40, 50, "Dire que vous avez terminé.", .99)
        monkeypatch.setattr(server, "locate_reply_text", locate)
        async def click(*args): clicks.append(args)
        hub.click_point = click
        await hub.choose_dialog_reply(7)
        assert calls == enlargements
        assert len(clicks) == 1 and clicks[0][:2] == (40, 50)
    asyncio.run(run())
