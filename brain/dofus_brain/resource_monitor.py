"""Small, bounded-overhead process memory samples for local diagnostics."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any


def _top_bytes(value: str) -> int | None:
    match = re.fullmatch(r"([\d.]+)([KMGT]?)\+?", value.strip(), re.IGNORECASE)
    if not match:
        return None
    return int(float(match.group(1)) * (1024 ** {"": 0, "K": 1, "M": 2, "G": 3, "T": 4}[match.group(2).upper()]))


def resource_sample(game_pids: set[int], directory: Path) -> dict[str, Any]:
    """Read current RSS without keeping a growing in-memory time series."""
    result = subprocess.run(["ps", "-axo", "pid=,rss=,comm="], capture_output=True,
                            text=True, timeout=5, check=True)
    processes = []
    for row in result.stdout.splitlines():
        parts = row.strip().split(None, 2)
        if len(parts) != 3:
            continue
        try:
            pid, rss_kib = int(parts[0]), int(parts[1])
        except ValueError:
            continue
        executable = Path(parts[2]).name.casefold()
        if pid == os.getpid():
            kind = "backend"
        elif pid in game_pids:
            kind = "game"
        elif executable in {"ollama", "ollama_llama_server"} or executable.startswith("ollama-"):
            kind = "ollama"
        elif executable == "terminal":
            kind = "terminal"
        else:
            continue
        processes.append({"kind": kind, "pid": pid, "rss_bytes": rss_kib * 1024})
    disk = shutil.disk_usage(directory)
    sample: dict[str, Any] = {"processes": processes, "disk_free_bytes": disk.free}
    if sys.platform == "darwin":
        # RSS excludes memory the kernel compressed or swapped out. Activity
        # Monitor's memory figure is closer to top's physical footprint.
        try:
            top = subprocess.run(["top", "-l", "1", "-stats", "pid,mem,compressed", "-n", "2000"],
                                 capture_output=True, text=True, timeout=8, check=True)
            by_pid = {p["pid"]: p for p in processes}
            for line in top.stdout.splitlines():
                fields = line.split()
                if len(fields) < 3 or not fields[0].isdigit():
                    continue
                process = by_pid.get(int(fields[0]))
                if process is not None:
                    footprint, compressed = _top_bytes(fields[1]), _top_bytes(fields[2])
                    if footprint is not None:
                        process["footprint_bytes"] = footprint
                    if compressed is not None:
                        process["compressed_bytes"] = compressed
        except (OSError, subprocess.SubprocessError):
            pass
        try:
            pressure = subprocess.run(["memory_pressure", "-Q"], capture_output=True,
                                      text=True, timeout=5, check=True)
            match = re.search(r"System-wide memory free percentage:\s*(\d+)%", pressure.stdout)
            if match:
                sample["system_memory_free_percent"] = int(match.group(1))
        except (OSError, subprocess.SubprocessError):
            pass
    return sample
