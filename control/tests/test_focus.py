from dofus_control.controller import Controller
from dofus_control.errors import WindowNotFrontmost
from dofus_control.types import Rect
from fakes import FakeBackend


def test_focus_waits_until_target_is_frontmost():
    backend = FakeBackend()
    backend.add_window(1, 42, "Dofus", Rect(0, 30, 800, 600))
    controller = Controller(app_name="Dofus", backend=backend, sleep=lambda _: None)

    controller.focus()

    assert backend.activations == [42]
    assert backend.frontmost_pid() == 42


def test_focus_reports_when_macos_never_activates_target():
    class RefusingBackend(FakeBackend):
        def activate(self, pid, handle=None):
            self.activations.append(pid)
            return True

    backend = RefusingBackend()
    backend.add_window(1, 42, "Dofus", Rect(0, 30, 800, 600))
    controller = Controller(app_name="Dofus", backend=backend, sleep=lambda _: None)

    try:
        controller.focus()
    except WindowNotFrontmost:
        pass
    else:
        raise AssertionError("focus must not claim success while another app remains frontmost")
