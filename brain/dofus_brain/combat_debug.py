"""Opt-in local combat diagnostics and a copy of the live packet capture."""
from __future__ import annotations

import json
import os
import stat
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any


class CombatDebug:
    def __init__(self, directory: Path):
        self.directory = Path(directory)
        self.settings_path = self.directory / "combat-debug-settings.json"
        self.enabled = False
        self.path: Path | None = None
        self.pcap_path: Path | None = None
        self._pcap_identity: tuple[int, int] | None = None
        self._pcap_offset = 0
        self._pcap_lock = threading.Lock()
        self._owner: tuple[int, int] | None = None
        if os.geteuid() == 0:
            try:
                uid, gid = int(os.environ["SUDO_UID"]), int(os.environ["SUDO_GID"])
                if uid > 0 and gid >= 0:
                    self._owner = (uid, gid)
            except (KeyError, ValueError):
                pass
        self._repair_recording_ownership()
        self.error: str | None = None
        self._last_snapshot: str | None = None
        self._event_offsets: dict[str, int] = {}
        try:
            self.enabled = json.loads(self.settings_path.read_text()).get("enabled") is True
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        if self.enabled:
            try:
                self._new_file()
            except OSError as exc:
                self.error = str(exc)

    def _new_file(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / f"combat-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}.jsonl"
        self.pcap_path = None
        self._pcap_identity = None
        self._pcap_offset = 0
        self.error = None
        self._last_snapshot = None
        self._event_offsets.clear()

    def _repair_recording_ownership(self) -> None:
        """Make this app's existing sudo-created recordings readable by its user."""
        if self._owner is None or not self.directory.is_dir():
            return
        for pattern in ("combat-*.jsonl", "combat-*.pcap"):
            for path in self.directory.glob(pattern):
                try:
                    info = path.lstat()
                    if stat.S_ISREG(info.st_mode) and info.st_uid == 0:
                        os.chown(path, *self._owner, follow_symlinks=False)
                except OSError:
                    continue

    def _set_fd_owner(self, fd: int) -> None:
        if self._owner is not None:
            os.fchown(fd, *self._owner)

    def status(self) -> dict[str, Any]:
        return {"enabled": self.enabled, "path": str(self.path) if self.path else None,
                "pcap_path": str(self.pcap_path) if self.pcap_path else None, "error": self.error}

    def set_enabled(self, enabled: bool) -> None:
        if enabled == self.enabled:
            return
        self.directory.mkdir(parents=True, exist_ok=True)
        if enabled:
            self._new_file()
        else:
            self.record("recording_stopped", {})
        self.settings_path.write_text(json.dumps({"enabled": enabled}) + "\n")
        self.enabled = enabled
        if enabled:
            self.record("recording_started", {})

    def record(self, kind: str, data: dict[str, Any]) -> None:
        if not self.enabled or self.path is None:
            return
        try:
            line = json.dumps({"time": time.time(), "kind": kind, **data}, ensure_ascii=False, default=str)
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as out:
                self._set_fd_owner(out.fileno())
                out.write(line + "\n")
        except (OSError, ValueError, TypeError) as exc:
            self.error = str(exc)

    def sync_pcap(self, source: str | Path) -> None:
        """Copy all captured bytes so far and append newly captured bytes.

        A restarted capture gets a separate PCAP with its own global header.
        Reading/writing is chunked to avoid loading a long session into RAM.
        """
        if not self.enabled or self.path is None:
            return
        with self._pcap_lock:
            if not self.enabled or self.path is None:
                return
            try:
                with Path(source).open("rb") as incoming:
                    info = os.fstat(incoming.fileno())
                    identity = (info.st_dev, info.st_ino)
                    if self._pcap_identity != identity or info.st_size < self._pcap_offset:
                        suffix = datetime.now().strftime("%H%M%S-%f")
                        self.pcap_path = self.directory / f"{self.path.stem}-{suffix}.pcap"
                        self._pcap_identity = identity
                        self._pcap_offset = 0
                    incoming.seek(self._pcap_offset)
                    fd = os.open(self.pcap_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                    with os.fdopen(fd, "ab") as output:
                        self._set_fd_owner(output.fileno())
                        while chunk := incoming.read(1024 * 1024):
                            output.write(chunk)
                            self._pcap_offset += len(chunk)
                if self.error and self.error.startswith("packet recording:"):
                    self.error = None
            except FileNotFoundError:
                return  # listener not started yet
            except OSError as exc:
                self.error = f"packet recording: {exc}"

    def reset_pcap_source(self) -> None:
        with self._pcap_lock:
            self._pcap_identity = None
            self._pcap_offset = 0

    def snapshot(self, data: dict[str, Any]) -> None:
        if not self.enabled:
            return
        signature = json.dumps(data, sort_keys=True, default=str)
        if signature != self._last_snapshot:
            self._last_snapshot = signature
            self.record("state", data)

    def fight_events(self, profile: str, events: list[dict[str, Any]]) -> None:
        if not self.enabled or not events:
            return
        latest = max((int(event.get("offset", -1)) for event in events), default=-1)
        previous = self._event_offsets.get(profile)
        if previous is None or latest < previous:
            # Include recent context at enable/reconnect, then every new event.
            fresh = events[-32:]
        else:
            fresh = [event for event in events if int(event.get("offset", -1)) > previous]
        for event in fresh:
            self.record("fight_event", {"profile": profile, "event": event})
        self._event_offsets[profile] = latest
