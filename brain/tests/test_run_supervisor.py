import os
from pathlib import Path
import shutil
import signal
import subprocess
import time


def test_backend_reload_when_supervisor_also_started_ollama(tmp_path):
    root = tmp_path / "project"
    (root / "brain/config").mkdir(parents=True)
    (root / "webapp/node_modules").mkdir(parents=True)
    (root / ".venv/bin").mkdir(parents=True)
    (root / ".venv/bin/activate").write_text("")
    (root / ".tools/ollama").mkdir(parents=True)
    shutil.copy(Path(__file__).parents[2] / "run.sh", root / "run.sh")
    fake = tmp_path / "bin"
    fake.mkdir()
    def executable(path, content):
        path.write_text("#!/bin/bash\n" + content + "\n")
        path.chmod(0o755)
    executable(fake / "ps", "exit 0")
    executable(fake / "lsof", "exit 1")
    executable(fake / "curl", "exit 1")
    sleeper = "trap 'exit 0' TERM INT; while :; do sleep .1; done"
    executable(root / ".tools/ollama/ollama", sleeper)
    executable(fake / "npm", sleeper)
    executable(fake / "python", 'echo "$$" >> "$TEST_BACKEND_PIDS"\n' + sleeper)
    env = dict(os.environ, PATH=f"{fake}:/usr/bin:/bin:/usr/sbin:/sbin", TEST_BACKEND_PIDS=str(tmp_path / "pids"))
    process = subprocess.Popen(["bash", str(root / "run.sh")], env=env, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        def wait_for(predicate):
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                if predicate():
                    return
                time.sleep(.1)
            raise AssertionError("supervisor did not restart backend")
        pidfile = tmp_path / "pids"
        wait_for(lambda: pidfile.exists() and len(pidfile.read_text().splitlines()) == 1)
        first = int(pidfile.read_text().splitlines()[0])
        (root / "brain/config/.backend-restart-request").write_text("restart\n")
        os.kill(first, signal.SIGTERM)
        wait_for(lambda: len(pidfile.read_text().splitlines()) == 2)
        assert process.poll() is None
        assert int(pidfile.read_text().splitlines()[1]) != first
    finally:
        os.killpg(process.pid, signal.SIGTERM)
        process.wait(timeout=5)
