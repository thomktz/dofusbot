"""Short, independently scoped recordings around a failed game action."""
from __future__ import annotations

import json
import os
import struct
import time
from datetime import datetime
from pathlib import Path
from typing import Any


class IncidentRecording:
    def __init__(self, directory: Path, capture: str | Path | None, offset: int | None,
                 expected_identity: tuple[int, int] | None = None):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        stem = f"incident-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}"
        self.trace = self.directory / f"{stem}.jsonl"
        self.pcap = self.directory / f"{stem}.pcap"
        self.capture = Path(capture) if capture else None
        self.offset = offset
        self.identity: tuple[int, int] | None = None
        self.endian: str | None = None
        self.error: str | None = None
        if self.capture is not None and isinstance(offset, int) and offset >= 24:
            try:
                with self.capture.open("rb") as src:
                    info = os.fstat(src.fileno())
                    header = src.read(24)
                    if expected_identity is not None and (info.st_dev, info.st_ino) != expected_identity:
                        raise ValueError("live capture changed before incident recording")
                    if len(header) != 24 or offset > info.st_size:
                        raise ValueError("capture offset is unavailable")
                    if header[:4] in (bytes.fromhex("d4c3b2a1"), bytes.fromhex("4d3cb2a1")):
                        self.endian = "<"
                    elif header[:4] in (bytes.fromhex("a1b2c3d4"), bytes.fromhex("a1b23c4d")):
                        self.endian = ">"
                    else:
                        raise ValueError("unsupported capture format")
                    self.identity = (info.st_dev, info.st_ino)
                    self._write_private(self.pcap, header)
            except (OSError, ValueError) as exc:
                self.error = str(exc)
        else:
            self.error = "no complete live capture offset available"
        self.record("started", {"capture_error": self.error})

    @staticmethod
    def _write_private(path: Path, data: bytes) -> None:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "ab") as output:
            if os.geteuid() == 0:
                try:
                    uid, gid = int(os.environ.get("SUDO_UID", "0")), int(os.environ.get("SUDO_GID", "0"))
                    if uid > 0 and gid >= 0:
                        os.fchown(output.fileno(), uid, gid)
                except (OSError, ValueError):
                    pass
            output.write(data)

    def record(self, kind: str, data: dict[str, Any]) -> None:
        line = json.dumps({"time": time.time(), "kind": kind, **data}, ensure_ascii=False, default=str)
        self._write_private(self.trace, (line + "\n").encode())

    def sync(self) -> None:
        if self.capture is None or self.identity is None or self.endian is None or self.offset is None:
            return
        try:
            with self.capture.open("rb") as src:
                info = os.fstat(src.fileno())
                if (info.st_dev, info.st_ino) != self.identity or info.st_size < self.offset:
                    raise ValueError("capture was replaced during incident")
                src.seek(self.offset)
                while True:
                    header = src.read(16)
                    if len(header) < 16:
                        break
                    length = struct.unpack(self.endian + "IIII", header)[2]
                    if length > 16 * 1024 * 1024:
                        raise ValueError("invalid packet length")
                    data = src.read(length)
                    if len(data) != length:
                        break
                    self._write_private(self.pcap, header + data)
                    self.offset += 16 + length
        except (OSError, ValueError) as exc:
            self.error = str(exc)

    def stop(self) -> None:
        self.sync()
        self.record("stopped", {"capture_error": self.error})
