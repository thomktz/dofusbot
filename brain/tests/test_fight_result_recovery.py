import asyncio
from types import SimpleNamespace

import numpy as np

from dofus_brain.perception.fight_end import CloseButtonReader
from dofus_brain.server import Hub


def test_result_reader_uses_whole_supplied_area_and_original_coordinates():
    frame = np.zeros((100, 200, 3), dtype=np.uint8)
    seen = []
    def recognize(image):
        seen.append(image.shape)
        return [SimpleNamespace(text='Combat terminé', box=(2, 2, 30, 8)),
                SimpleNamespace(text='Fermer', box=(170, 92, 190, 98))]
    button = CloseButtonReader(SimpleNamespace(recognize=recognize)).read(frame, 2)
    assert seen == [frame.shape]
    assert (button.kind, button.x, button.y) == ('fight_result', 90, 47.5)


def test_already_open_result_is_closed_only_when_confirmed_and_outside_fight():
    async def scenario():
        hub = object.__new__(Hub)
        hub._active_profile_id = 'one'
        hub._profile_processes = {}
        hub.bus = SimpleNamespace(log=lambda *args: None)
        frame = SimpleNamespace(image=None, scale=1)
        hub._allowed_ocr_image = lambda f: f.image
        result = {'fight': {'active': False}}
        hub._selected_result = lambda: result
        button = SimpleNamespace(kind='fight_result', x=4, y=5)
        hub.agent = SimpleNamespace(ctl=SimpleNamespace(capture=lambda: frame),
                                    perceiver=SimpleNamespace(closer=SimpleNamespace(read=lambda *args: button)))
        actions = []
        async def send(action):
            actions.append(action)
            return True
        hub._execute_profile_action = send
        assert await hub._dismiss_visible_fight_result('one')
        result['fight']['active'] = True
        assert not await hub._dismiss_visible_fight_result('one')
        assert actions == [{'kind': 'key', 'key': 'escape', 'reason': 'close detected fight_result'}]
    asyncio.run(scenario())
