from types import SimpleNamespace

from dofus_brain.resource_monitor import resource_sample


def test_resource_sample_tracks_only_relevant_processes(monkeypatch, tmp_path):
    def run(args, **kwargs):
        if args[0] == "ps":
            return SimpleNamespace(stdout="10 100 /usr/bin/python\n20 200 /Applications/Dofus\n30 300 /tmp/ollama\n40 400 /tmp/unrelated\n")
        return SimpleNamespace(stdout="System-wide memory free percentage: 42%\n")
    monkeypatch.setattr("dofus_brain.resource_monitor.subprocess.run", run)
    monkeypatch.setattr("dofus_brain.resource_monitor.os.getpid", lambda: 10)
    monkeypatch.setattr("dofus_brain.resource_monitor.shutil.disk_usage", lambda _: SimpleNamespace(free=999))
    sample = resource_sample({20}, tmp_path)
    assert [(p["kind"], p["rss_bytes"]) for p in sample["processes"]] == [
        ("backend", 102400), ("game", 204800), ("ollama", 307200)]
    assert sample["disk_free_bytes"] == 999


def test_mac_reports_footprint_and_compressed_memory(monkeypatch, tmp_path):
    def run(args, **kwargs):
        if args[0] == 'ps':
            return SimpleNamespace(stdout='10 100 /usr/bin/python\n20 200 /Applications/Terminal\n')
        if args[0] == 'top':
            return SimpleNamespace(stdout='PID MEM CMPRS\n10 596M 458M\n20 17.7G 17G\n')
        return SimpleNamespace(stdout='System-wide memory free percentage: 37%\n')
    monkeypatch.setattr('dofus_brain.resource_monitor.subprocess.run', run)
    monkeypatch.setattr('dofus_brain.resource_monitor.os.getpid', lambda: 10)
    monkeypatch.setattr('dofus_brain.resource_monitor.sys.platform', 'darwin')
    sample = resource_sample(set(), tmp_path)
    assert sample['processes'][1]['footprint_bytes'] == int(17.7 * 1024**3)
    assert sample['processes'][1]['compressed_bytes'] == 17 * 1024**3
    assert sample['processes'][1]['rss_bytes'] == 200 * 1024
