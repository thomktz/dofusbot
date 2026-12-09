import asyncio
from types import SimpleNamespace

from dofus_brain.server import Hub
from dofus_brain.world.client_lifecycle import ClientLifecycleManager


def test_stop_game_cleans_its_services_and_keeps_other_profile(monkeypatch):
    async def scenario():
        hub = object.__new__(Hub)
        manager = ClientLifecycleManager()
        manager.mark_launched("cra1", 123)
        manager.mark_launched("enu1", 456)
        hub._client_lifecycle = manager
        closed = []
        proc = SimpleNamespace(pid=123, close=lambda: closed.append("process"), _process=SimpleNamespace(poll=lambda: 0))
        other = SimpleNamespace(pid=456)
        hub._profile_processes = {"cra1": proc, "enu1": other}
        hub._profile_zaaps = {"cra1": SimpleNamespace(stop=lambda: closed.append("zaap"))}
        hub._profile_proxies = {"cra1": SimpleNamespace(stop=lambda: closed.append("proxy"))}
        hub._profile_observations = {}
        hub._profile_live_ports = {}
        hub._network_status = {}
        hub._active_profile_id = "cra1"
        hub.account_manager = SimpleNamespace(active_account_id=0)
        hub._agent_goals = {}
        hub._auto_fight = SimpleNamespace(enabled=False)
        hub.bus = SimpleNamespace(log=lambda *args: None)
        hub.broadcast = lambda *args: None
        hub.accounts_payload = lambda: {}
        sent = []
        monkeypatch.setattr("dofus_brain.server.os.kill", lambda pid, sig: sent.append((pid, sig)))
        result = await hub.stop_dofus("cra1")
        assert result["state"] == "stopped" and sent[0][0] == 123
        assert set(closed) == {"process", "proxy", "zaap"}
        assert manager.get_or_create("cra1").state == "idle"
        assert hub._profile_processes["enu1"] is other
        assert manager.get_or_create("enu1").state == "launched"
    asyncio.run(scenario())
