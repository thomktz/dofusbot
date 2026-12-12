"""Small, dependency-free reader for a bounded Dofus TCP capture.

This is deliberately read-only: it parses an already-created pcap and never
replays packets or sends anything to the game.
"""
from __future__ import annotations

import re
import struct
import json
import socket
from collections import deque
from copy import copy, deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class NetworkMember:
    monster_id: int
    raw_field_4: int | None = None
    name: str | None = None
    levels: list[int] = field(default_factory=list)
    level_override: int | None = None
    xp_levels: list[int] = field(default_factory=list)
    cell: int | None = None

    @property
    def grade(self) -> int | None:
        return self.raw_field_4

    @property
    def level(self) -> int | None:
        if self.level_override is not None:
            return self.level_override
        if self.grade is None or not self.levels or self.grade < 1:
            return None
        return self.levels[min(self.grade - 1, len(self.levels) - 1)]

    @property
    def xp(self) -> int | None:
        if self.grade is None or not self.xp_levels or self.grade < 1:
            return None
        return self.xp_levels[min(self.grade - 1, len(self.xp_levels) - 1)]


@dataclass
class NetworkGroup:
    entity_id: int
    cell: int | None
    members: list[NetworkMember] = field(default_factory=list)


@dataclass
class NetworkPlayer:
    entity_id: int
    name: str | None
    cell: int | None


@dataclass
class NetworkCharacter:
    """Character values decoded from CharacterCharacteristicsEvent.

    The client build uses an obfuscated Any alias (``krg``).  The surrounding
    record is stable: XP bounds and life are scalar fields, while AP/MP are
    entries in the characteristic list.  Keep unknown values absent rather
    than guessing from screenshots.
    """
    experience: int | None = None
    experience_next: int | None = None
    experience_floor: int | None = None
    energy_points: int | None = None
    hp: int | None = None
    hp_max: int | None = None
    pa: int | None = None
    pm: int | None = None
    level: int | None = None
    name: str | None = None
    entity_id: int | None = None
    cell: int | None = None
    server_id: int | None = None
    breed_id: int | None = None
    appearance_skins: list[int] = field(default_factory=list)
    characteristics: dict[str, int] = field(default_factory=dict)


# Characteristic IDs are shared by role-play and fight stat records.
SHIELD_CHARACTERISTIC = 96
COMBAT_CHARACTERISTICS = {10: "strength", 13: "chance", 14: "agility", 15: "intelligence",
    16: "damage", 18: "critical_hit", 19: "range", 25: "power", 33: "earth_resistance", 34: "fire_resistance",
    35: "water_resistance", 36: "air_resistance", 37: "neutral_resistance",
    54: "earth_resistance_flat", 55: "fire_resistance_flat", 56: "water_resistance_flat",
    57: "air_resistance_flat", 58: "neutral_resistance_flat", 86: "critical_damage",
    88: "earth_damage", 89: "fire_damage", 90: "water_damage", 91: "air_damage", 92: "neutral_damage",
    98: "spell_damage_percent", 107: "damage_multiplier", 120: "distance_multiplier",
    123: "spell_multiplier", 125: "melee_multiplier"}


def _characteristic_total(record: bytes) -> tuple[int | None, int | None]:
    """Decode the current obfuscated value/detailed/usable stat union."""
    fields = _fields(record)
    stat_id = next((int(v) for n, w, v in fields if n == 2 and w == 0), None)
    for n, w, blob in fields:
        if w != 2 or n not in (1, 3, 5):
            continue
        values = [(x, _signed(v)) for x, wire, v in _fields(blob) if wire == 0]
        if n == 3:  # simple value: absent scalar is protobuf's zero
            return stat_id, next((value for _, value in values), 0)
        # For detailed values the numbered fields are components of the
        # effective stat. Usable AP/MP are handled separately below.
        return stat_id, sum(value for _, value in values)
    return stat_id, None


def _usable_points(record: bytes) -> tuple[int | None, int | None]:
    """Current AP/MP from the captured detailed-usable characteristic.

    In this protocol build field 7 repeats points spent as a positive counter;
    field 6 already contains its negative effect. Adding both reports the
    unspent base instead of the usable value.
    """
    fields = _fields(record)
    ident = next((int(v) for n, w, v in fields if n == 2 and w == 0), None)
    for n, w, blob in fields:
        if n == 1 and w == 2:
            values = [(field, _signed(value)) for field, wire, value in _fields(blob) if wire == 0]
            return ident, max(0, sum(value for field, value in values if field != 7))
    return ident, None


@dataclass
class NetworkProtocolEvent:
    """One server Any message, retained even when its alias is not decoded."""
    offset: int
    alias: str
    size: int
    scalar_fields: dict[str, list[int]] = field(default_factory=dict)


@dataclass
class NetworkInventory:
    """Inventory reducer based on AstraBot's InventoryContent/Object events."""
    kamas: int | None = None
    weight: int | None = None
    weight_max: int | None = None
    objects: list[dict[str, int | None]] = field(default_factory=list)
    observed: bool = False
    seen_gids: list[int] = field(default_factory=list)


@dataclass
class NetworkJob:
    job_id: int | None = None
    level: int | None = None
    xp: int | None = None
    xp_floor: int | None = None
    xp_next: int | None = None
    update_offset: int | None = None


@dataclass
class NetworkDialog:
    actor_id: int | None = None
    message_id: int | None = None
    params: list[str] = field(default_factory=list)
    replies: list[int] = field(default_factory=list)
    stages: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class CapturedFlow:
    """One TCP/5555 conversation preserved separately from other clients."""
    client_host: str
    client_port: int
    server_host: str
    server_port: int
    server_stream: bytes
    client_stream: bytes
    packets: int
    first_seen_order: int = 0
    zone_bonus_receipt: tuple[int, float] | None = None


_ZONE_BONUS_ENVELOPE = b"\x0a\x13type.ankama.com/mcr"


class IncrementalCaptureFlows:
    """Tail an append-only tcpdump PCAP without rereading its old records.

    ``tcpdump -U`` appends a complete PCAP record at a time.  The dashboard
    used to read and reassemble every prior record once per monitor tick;
    that made a long play session progressively less responsive.  This reader
    retains the small TCP reassembly state in memory and consumes only newly
    appended records.  A capture replacement/truncation resets it safely.

    Decoding game protobufs remains deliberately separate: callers can use
    :attr:`changed_client_ports` to skip decoding flows that received no new
    packets, while retaining the existing complete-state decoder as the
    protocol authority.
    """

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._offset = 0
        self._identity: tuple[int, int] | None = None
        self._endian: str | None = None
        self._flows: dict[tuple[str, int, str, int], dict[str, Any]] = {}
        self.changed_client_ports: set[int] = set()
        self.changed = False
        self._flow_counter = 0

    def _reset(self) -> None:
        self._offset = 0
        self._endian = None
        self._flows.clear()
        self.changed_client_ports.clear()
        self.changed = False
        self._flow_counter = 0

    @staticmethod
    def _append(record: dict[str, Any], direction: str, seq: int, payload: bytes) -> bool:
        """Append one TCP segment, ignoring retransmits without rebuilding.

        Loopback/game TCP captures are ordered in practice.  On an unlikely
        earlier out-of-order packet we rebuild that one direction from its
        retained segments, preserving the old reader's correctness.
        """
        segments: list[tuple[int, bytes]] = record[f"{direction}_segments"]
        stream: bytearray = record[direction]
        end = record[f"{direction}_end"]
        dirty = False
        if end is None:
            stream.extend(payload)
            record[f"{direction}_end"] = seq + len(payload)
            dirty = bool(payload)
        elif seq == end:
            stream.extend(payload)
            record[f"{direction}_end"] = seq + len(payload)
            dirty = bool(payload)
        elif seq < end and seq + len(payload) > end:
            stream.extend(payload[end - seq:])
            record[f"{direction}_end"] = seq + len(payload)
            dirty = True
        segments.append((seq, payload))
        gaps = record.setdefault(f"{direction}_gaps", [])
        if end is not None and seq > end:
            gaps.append((seq, payload))
        # Do not concatenate bytes past a TCP gap.  They may contain half a
        # protobuf frame; splicing them in permanently corrupts every later
        # message. Hold those segments until the missing bytes arrive.
        if dirty and gaps:
            while gaps:
                cursor = record[f"{direction}_end"]
                gaps[:] = [(start, data) for start, data in gaps if start + len(data) > cursor]
                next_segment = next(((start, data) for start, data in sorted(gaps)
                                     if start <= cursor), None)
                if next_segment is None:
                    break
                start, data = next_segment
                stream.extend(data[cursor - start:])
                record[f"{direction}_end"] = start + len(data)
                dirty = True
        # A segment that starts before the first one can fill a genuine early
        # gap.  Rare, but a one-flow reassembly is cheap and safer than
        # silently corrupting a protocol frame.
        if segments and seq < min(item[0] for item in segments[:-1] or [(seq, payload)]):
            ordered = sorted(segments)
            rebuilt = bytearray()
            cursor = ordered[0][0]
            for start, data in ordered:
                if start > cursor:
                    break
                if start + len(data) > cursor:
                    rebuilt.extend(data[cursor - start:])
                    cursor = start + len(data)
            record[direction] = rebuilt
            record[f"{direction}_end"] = cursor
            record[f"{direction}_gaps"] = [(start, data) for start, data in ordered if start > cursor]
            dirty = True
        return dirty

    def _consume(self, packet: bytes, received_at: float | None = None) -> None:
        if len(packet) < 54:
            return
        ethertype = struct.unpack_from("!H", packet, 12)[0]
        ip = packet[14:]
        if ethertype == 0x0800 and len(ip) >= 20 and ip[0] >> 4 == 4:
            if ip[9] != 6:
                return
            ihl = (ip[0] & 15) * 4
            if len(ip) < ihl + 20:
                return
            source, target = socket.inet_ntop(socket.AF_INET, ip[12:16]), socket.inet_ntop(socket.AF_INET, ip[16:20])
        elif ethertype == 0x86DD and len(ip) >= 40 and ip[0] >> 4 == 6:
            if ip[6] != 6:
                return
            ihl = 40
            source, target = socket.inet_ntop(socket.AF_INET6, ip[8:24]), socket.inet_ntop(socket.AF_INET6, ip[24:40])
        else:
            return
        tcp = ip[ihl:]
        if len(tcp) < 20:
            return
        sport, dport, seq, _, offset_flags, _ = struct.unpack_from("!HHIIBB", tcp, 0)
        tcp_length = ((offset_flags >> 4) & 15) * 4
        if tcp_length < 20 or len(tcp) < tcp_length or (sport != 5555 and dport != 5555):
            return
        payload = tcp[tcp_length:]
        if not payload:
            return
        server_to_client = sport == 5555
        client_host, client_port = (target, dport) if server_to_client else (source, sport)
        server_host, server_port = (source, sport) if server_to_client else (target, dport)
        key = (client_host, client_port, server_host, server_port)
        record = self._flows.get(key)
        if record is None:
            self._flow_counter += 1
            record = {"server": bytearray(), "client": bytearray(),
                      "server_end": None, "client_end": None,
                      "server_segments": [], "client_segments": [], "packets": 0,
                      "first_seen_order": self._flow_counter}
            self._flows[key] = record
        direction = "server" if server_to_client else "client"
        record["packets"] += 1
        previous_size = len(record["server"]) if server_to_client else 0
        previous_base = (record["server_end"] or 0) - previous_size
        if self._append(record, direction, seq, payload):
            if server_to_client and received_at is not None:
                stream = record["server"]
                if previous_size and record["server_end"] - len(stream) != previous_base:
                    record.pop("zone_bonus_receipt", None)
                else:
                    offset = stream.rfind(_ZONE_BONUS_ENVELOPE, max(0, previous_size - len(_ZONE_BONUS_ENVELOPE) + 1))
                    if offset >= 0:
                        record["zone_bonus_receipt"] = (offset, received_at)
            self.changed = True
            self.changed_client_ports.add(int(client_port))

    def poll(self) -> list[CapturedFlow]:
        """Read only complete records appended since the prior call."""
        stat = self.path.stat()
        identity = (int(stat.st_dev), int(stat.st_ino))
        if self._identity != identity or (self._offset and stat.st_size < self._offset):
            self._reset()
            self._identity = identity
        self.changed_client_ports.clear()
        self.changed = False
        with self.path.open("rb") as fh:
            if self._offset == 0:
                header = fh.read(24)
                if len(header) < 24:
                    return []
                magic = struct.unpack_from("<I", header)[0]
                self._endian = "<" if magic == 0xA1B2C3D4 else ">" if magic == 0xD4C3B2A1 else None
                if self._endian is None:
                    raise ValueError("unsupported pcap format")
                self._offset = 24
            fh.seek(self._offset)
            while True:
                record_at = self._offset
                header = fh.read(16)
                if not header or len(header) < 16:
                    break
                sec, usec, caplen, _ = struct.unpack(self._endian + "IIII", header)
                packet = fh.read(caplen)
                if len(packet) < caplen:
                    # tcpdump may be halfway through writing the final record.
                    fh.seek(record_at)
                    break
                self._offset = record_at + 16 + caplen
                self._consume(packet, sec + usec / 1_000_000)
        # The monitor retains its last decoded snapshot if no Dofus payload
        # arrived.  Avoid copying an ever-growing TCP stream three times per
        # second on those idle ticks.
        if not self.changed:
            return []
        return self.snapshot()

    def snapshot(self, client_ports: set[int] | None = None) -> list[CapturedFlow]:
        """Materialize retained streams for newly identified sockets without waiting for another packet."""
        return [CapturedFlow(client_host, client_port, server_host, server_port,
                             bytes(record["server"]), bytes(record["client"]), int(record["packets"]),
                             int(record["first_seen_order"]), record.get("zone_bonus_receipt"))
                for (client_host, client_port, server_host, server_port), record in sorted(self._flows.items())
                if client_ports is None or client_port in client_ports]


def _quest_completion(blob: bytes) -> dict[str, int | None] | None:
    fields = {field: int(value) for field, wire, value in _fields(blob)
              if wire == 0 and field in (1, 2)}
    return {"current": fields.get(1), "max": fields.get(2)} if fields else None


def _quest_objective(blob: bytes) -> dict[str, Any] | None:
    """Decode the current Astra-verified ``ibf`` QuestObjective message.

    Astra's current generated protobuf calls ``ibf.fqfl`` (wire field 1)
    ``objective_reached`` and maps ``ibf.fqfo`` (wire field 4) to
    ``objective_id``.  On the current live client, however, this wire bit is
    set for objectives still shown as *to do* in the quest UI.  Preserve that
    observed raw state and expose the inverse as our stable ``reached``
    contract; otherwise the runner treats every completed visit as pending.
    """
    fields = _fields(blob)
    objective_id = next((int(value) for field, wire, value in fields
                         if field == 4 and wire == 0 and int(value) > 0), None)
    if objective_id is None:
        return None
    protocol_pending = bool(next((int(value) for field, wire, value in fields
                                  if field == 1 and wire == 0), 0))
    reached = not protocol_pending
    completion_blob = next((value for field, wire, value in fields if field == 3 and wire == 2), None)
    # Protobuf fields may arrive in any order and default-valued scalars may
    # be omitted. Do not accidentally treat a lone maximum as the current
    # count, or claim a missing value was observed on the wire.
    completion = _quest_completion(completion_blob) if completion_blob is not None else None
    params: list[str] = []
    for field, wire, value in fields:
        if field != 2 or wire != 2:
            continue
        try:
            text = value.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if text and text.isprintable():
            params.append(text)
    return {"objective_id": objective_id, "reached": reached,
            "protocol_pending": protocol_pending,
            "params": params, "completion": completion}


def _quest_active(blob: bytes) -> dict[str, Any] | None:
    """Decode one active-quest record by its nested Details/objectives shape."""
    fields = _fields(blob)
    scalars = [int(v) for _, wire, v in fields if wire == 0 and int(v) > 0]
    if not scalars:
        return None
    for _, wire, details_blob in fields:
        if wire != 2:
            continue
        details = _fields(details_blob)
        objective_blobs = [value for _, inner_wire, value in details if inner_wire == 2]
        objectives = [objective for value in objective_blobs if (objective := _quest_objective(value)) is not None]
        if not objectives and not objective_blobs:
            continue
        step_values = [int(v) for _, inner_wire, v in details if inner_wire == 0 and int(v) > 0]
        # Quest IDs are carried at the record level and are normally the only
        # positive scalar there.  If future builds add another scalar, prefer
        # the first field in wire order over a numerical guess.
        return {"quest_id": scalars[0], "step_id": step_values[0] if step_values else None,
                "objectives": objectives}
    return None


def _quests(stream: bytes) -> dict[str, Any]:
    """Keep full quest state in protocol IDs; local data joins happen in the hub.

    AstraBot supplies the current aliases, but current Dofus builds reorder
    protobuf fields.  Active snapshots are therefore recognized from the
    stable nested QuestActive → Details → Objective message shape rather than
    hard-coding a field number.
    """
    active: dict[int, dict[str, Any]] = {}
    completed: set[int] = set()
    snapshot_observed = False
    for _, typ, value in _any_events(stream):
        fs = _fields(value)
        if typ == "ica":  # QuestsEvent snapshot
            snapshot_observed = True
            # A snapshot replaces (rather than appends to) active state.
            active.clear()
            completed.clear()
            for _, wire, blob in (item for item in fs if item[1] == 2):
                rec = _fields(blob)
                # Current finished records are two scalar fields (count, ID).
                # Active records have a nested Details message and are handled
                # separately below.
                quest_id = next((int(v) for n, w, v in rec if n == 2 and w == 0), None) if not any(w == 2 for _, w, _ in rec) else None
                if quest_id is not None and quest_id > 0:
                    completed.add(quest_id)
                    # A repeatable quest may be active and also appear in
                    # completion history. Both records belong to the same
                    # snapshot; their order must not change the active set.
                elif decoded := _quest_active(blob):
                    active[int(decoded["quest_id"])] = decoded
        elif typ == "icb":  # QuestStartedEvent
            quest_id = next((int(v) for _, w, v in fs if w == 0 and v > 0), None)
            if quest_id is not None:
                active.setdefault(quest_id, {"quest_id": quest_id, "objectives": []})
        elif typ == "ibc":  # QuestValidatedEvent
            quest_id = next((int(v) for _, w, v in fs if w == 0 and v > 0), None)
            if quest_id is not None:
                completed.add(quest_id); active.pop(quest_id, None)
        elif typ == "ici":  # QuestStepStartedEvent
            vals = [int(v) for _, w, v in fs if w == 0 and v > 0]
            if len(vals) >= 2:
                # Prefer a value already known as a quest ID.  Obfuscated
                # field ordering is not a safe semantic contract by itself.
                quest_id = next((value for value in vals if value in active), vals[0])
                step_id = next((value for value in vals if value != quest_id), vals[1])
                current = active.setdefault(quest_id, {"quest_id": quest_id, "objectives": []})
                if current.get("step_id") != step_id:
                    # Objectives belong to the previous step until a fresh
                    # QuestStepInformationEvent supplies the new list.
                    current["objectives"] = []
                current["step_id"] = step_id
        elif typ == "ibe":  # QuestStepValidatedEvent
            vals = [int(v) for _, w, v in fs if w == 0 and v > 0]
            if len(vals) >= 2:
                quest_id = next((value for value in vals if value in active), vals[0])
                step_id = next((value for value in vals if value != quest_id), vals[1])
                active.setdefault(quest_id, {"quest_id": quest_id, "objectives": []})["validated_step_id"] = step_id
        elif typ == "icj":  # QuestStepInformationEvent, one nested QuestActive
            for _, wire, blob in fs:
                if wire == 2 and (decoded := _quest_active(blob)):
                    active[int(decoded["quest_id"])] = decoded
        elif typ == "ibs":  # QuestsFollowedEvent, repeated QuestActive
            for _, wire, blob in fs:
                if wire == 2 and (decoded := _quest_active(blob)):
                    active[int(decoded["quest_id"])] = decoded
        elif typ == "ibw":
            # Current-client objective counter update. Captured events use
            # field 4 for quest, field 1 for objective and field 3 for the
            # same ibp completion message found in the next quest snapshot.
            # Update only an objective already introduced by the server; the
            # counter is not an objective-validation event.
            quest_id = next((int(v) for n, w, v in fs if n == 4 and w == 0), None)
            objective_id = next((int(v) for n, w, v in fs if n == 1 and w == 0), None)
            completion_blob = next((v for n, w, v in fs if n == 3 and w == 2), None)
            completion = _quest_completion(completion_blob) if completion_blob is not None else None
            if quest_id is not None and objective_id is not None and completion is not None:
                for objective in active.get(quest_id, {}).get("objectives", []):
                    if objective.get("objective_id") == objective_id:
                        old = objective.get("completion") or {}
                        objective["completion"] = {key: value if value is not None else old.get(key)
                                                   for key, value in completion.items()}
        elif typ == "ibg":  # QuestObjectiveValidatedEvent
            vals = [int(v) for _, w, v in fs if w == 0 and v > 0]
            if len(vals) >= 2:
                quest_id = next((value for value in vals if value in active), vals[0])
                objective_id = next((value for value in vals if value != quest_id), vals[1])
                for objective in active.get(quest_id, {}).get("objectives", []):
                    if objective.get("objective_id") == objective_id:
                        objective["reached"] = True
                        # Keep the raw flag from the last snapshot for
                        # diagnostics; this later event supersedes it.
                        objective["validated_after_snapshot"] = True
    return {"active": list(active.values()), "completed": [{"quest_id": q} for q in sorted(completed)],
            "snapshot_observed": snapshot_observed}


def _achievements(stream: bytes) -> dict[str, list[dict[str, Any]]]:
    """Decode achievement aliases verified in Astra's current protobuf map.

    ``mdo`` is ``AchievementsDetailedEvent`` and ``mdp`` is the completion
    event.  Unknown achievement-shaped packets are deliberately ignored.
    """
    detailed: dict[int, dict[str, Any]] = {}
    completed: set[int] = set()
    for _, typ, value in _any_events(stream):
        if typ == "mdo":  # AchievementsDetailedEvent.achievements
            for _, wire, blob in _fields(value):
                if wire != 2:
                    continue
                fields = _fields(blob)
                achievement_id = next((int(raw) for number, kind, raw in fields if number == 1 and kind == 0), None)
                if achievement_id is None:
                    continue
                objectives = []
                for number, kind, objective_blob in fields:
                    if number != 2 or kind != 2:
                        continue
                    values = {field: raw for field, obj_wire, raw in _fields(objective_blob) if obj_wire == 0}
                    if 1 in values:
                        objectives.append({"objective_id": int(values[1]), "max": int(values.get(2, 0)),
                                           "current": int(values[3]) if 3 in values else None})
                detailed[achievement_id] = {"achievement_id": achievement_id, "objectives": objectives}
        elif typ == "mdp":  # AchievementsEvent.achieved_achievements
            for _, wire, blob in _fields(value):
                if wire != 2:
                    continue
                achievement_id = next((int(raw) for number, kind, raw in _fields(blob) if number == 1 and kind == 0), None)
                if achievement_id is not None:
                    completed.add(achievement_id)
    return {"detailed": [detailed[key] for key in sorted(detailed)],
            "completed": [{"achievement_id": key} for key in sorted(completed)]}


@dataclass
class NetworkScan:
    groups: list[NetworkGroup]
    players: list[NetworkPlayer]
    packets: int
    bytes: int
    fight_monsters: list[NetworkMember] = field(default_factory=list)
    fight_players: list[NetworkPlayer] = field(default_factory=list)
    placement_moves: list[int] = field(default_factory=list)
    fight_map_id: int | None = None
    fight_events: list[dict[str, Any]] = field(default_factory=list)
    fight_cast_requests: list[dict[str, int]] = field(default_factory=list)
    movement_request_offset: int | None = None
    map_id: int | None = None
    map_events: list[dict[str, Any]] = field(default_factory=list)
    interactives: list[dict[str, Any]] = field(default_factory=list)
    stated_elements: list[dict[str, Any]] = field(default_factory=list)
    character: NetworkCharacter = field(default_factory=NetworkCharacter)
    protocol_events: list[NetworkProtocolEvent] = field(default_factory=list)
    inventory: NetworkInventory = field(default_factory=NetworkInventory)
    market: dict[str, Any] = field(default_factory=dict)
    jobs: list[NetworkJob] = field(default_factory=list)
    profession_events: list[dict[str, Any]] = field(default_factory=list)
    forgemage_result: dict[str, Any] | None = None
    dialog: NetworkDialog | None = None
    craft: dict[str, Any] | None = None
    storage: dict[str, Any] | None = None
    spells: list[dict[str, Any]] = field(default_factory=list)
    shortcuts: list[dict[str, Any]] = field(default_factory=list)
    fight_loadouts: dict[int, dict[str, Any]] = field(default_factory=dict)
    quests: dict[str, Any] = field(default_factory=lambda: {"active": [], "completed": [], "snapshot_observed": False})
    achievements: dict[str, list[dict[str, Any]]] = field(default_factory=lambda: {"detailed": [], "completed": []})
    protocol_version: str = "3.7"
    fight_terrain: dict[str, Any] | None = None
    zone_bonuses: dict[str, Any] | None = None


def _varint(buf: bytes, i: int) -> tuple[int, int]:
    value = shift = 0
    while i < len(buf):
        b = buf[i]
        i += 1
        value |= (b & 0x7F) << shift
        if b < 0x80:
            return value, i
        shift += 7
    raise ValueError("truncated varint")


def _fields(buf: bytes) -> list[tuple[int, int, Any]]:
    i, out = 0, []
    while i < len(buf):
        try:
            key, i = _varint(buf, i)
        except ValueError:
            # TCP captures can end in the middle of an application frame.
            # Keep complete fields already decoded instead of failing the scan.
            break
        number, wire = key >> 3, key & 7
        try:
            if wire == 0:
                value, i = _varint(buf, i)
            elif wire == 1:
                if i + 8 > len(buf): break
                value, i = buf[i:i + 8], i + 8
            elif wire == 2:
                size, i = _varint(buf, i)
                if i + size > len(buf): break
                value, i = buf[i:i + size], i + size
            elif wire == 5:
                if i + 4 > len(buf): break
                value, i = buf[i:i + 4], i + 4
            else:
                break
        except ValueError:
            break
        out.append((number, wire, value))
    return out


def _packed_varints(buf: bytes) -> list[int]:
    """Decode a protobuf packed uint32/int32 field (used by fight paths)."""
    out: list[int] = []
    i = 0
    while i < len(buf):
        value, i = _varint(buf, i)
        out.append(_signed(value))
    return out


def _signed(value: int) -> int:
    return value - (1 << 64) if value >= (1 << 63) else value


def _pcap_streams(path: Path) -> tuple[bytes, bytes, int]:
    raw = path.read_bytes()
    if len(raw) < 24:
        raise ValueError("pcap header is truncated")
    magic = struct.unpack_from("<I", raw)[0]
    endian = "<" if magic == 0xA1B2C3D4 else ">" if magic == 0xD4C3B2A1 else None
    if endian is None:
        raise ValueError("unsupported pcap format")
    off, packets, segments = 24, 0, {"server": [], "client": []}
    while off + 16 <= len(raw):
        _, _, caplen, _ = struct.unpack_from(endian + "IIII", raw, off)
        off += 16
        # tcpdump writes while the dashboard reads.  Treat a trailing partial
        # record as "not available yet", never as a monitor-killing error.
        if caplen < 0 or off + caplen > len(raw):
            break
        packet = raw[off:off + caplen]
        off += caplen
        packets += 1
        if len(packet) < 54:
            continue
        ethertype = struct.unpack_from("!H", packet, 12)[0]
        ip = packet[14:]
        if ethertype == 0x0800 and ip[0] >> 4 == 4:
            if ip[9] != 6:
                continue
            ihl = (ip[0] & 15) * 4
        elif ethertype == 0x86DD and ip[0] >> 4 == 6:
            # Dofus currently uses IPv4 for the game socket, but the UI
            # capture is port-scoped, so accept the IPv6 form too.
            if ip[6] != 6:
                continue
            ihl = 40
        else:
            continue
        tcp = ip[ihl:]
        if len(tcp) < 20:
            continue
        sport, dport, seq, _, offset_flags, _ = struct.unpack_from("!HHIIBB", tcp, 0)
        if sport != 5555 and dport != 5555:
            continue
        payload = tcp[((offset_flags >> 4) & 15) * 4:]
        if payload:
            segments["server" if sport == 5555 else "client"].append((seq, payload))
    streams = []
    for direction in ("server", "client"):
        chunks = sorted(segments[direction]); stream, end = bytearray(), None
        for seq, payload in chunks:
            if end is None:
                stream.extend(payload); end = seq + len(payload)
            elif seq >= end:
                stream.extend(payload); end = seq + len(payload)
            elif seq + len(payload) > end:
                stream.extend(payload[end - seq:]); end = seq + len(payload)
        streams.append(bytes(stream))
    return streams[0], streams[1], packets


def _reassemble(segments: list[tuple[int, bytes]]) -> bytes:
    stream, end = bytearray(), None
    for seq, payload in sorted(segments):
        if end is None:
            stream.extend(payload); end = seq + len(payload)
        elif seq >= end:
            stream.extend(payload); end = seq + len(payload)
        elif seq + len(payload) > end:
            stream.extend(payload[end - seq:]); end = seq + len(payload)
    return bytes(stream)


def capture_flows(path: str | Path) -> list[CapturedFlow]:
    """Read each port-5555 client flow independently; never merge accounts.

    The old compatibility reader intentionally returned one combined stream.
    That is acceptable for a single client but corrupts identity when two
    Dofus processes are live.  Flow-local source ports are later matched to
    the OS process table before a profile can receive input.
    """
    raw = Path(path).read_bytes()
    if len(raw) < 24:
        raise ValueError("pcap header is truncated")
    magic = struct.unpack_from("<I", raw)[0]
    endian = "<" if magic == 0xA1B2C3D4 else ">" if magic == 0xD4C3B2A1 else None
    if endian is None:
        raise ValueError("unsupported pcap format")
    off = 24
    flows: dict[tuple[str, int, str, int], dict[str, Any]] = {}
    while off + 16 <= len(raw):
        _, _, caplen, _ = struct.unpack_from(endian + "IIII", raw, off)
        off += 16
        packet = raw[off:off + caplen]
        off += caplen
        if len(packet) < 54:
            continue
        ethertype = struct.unpack_from("!H", packet, 12)[0]
        ip = packet[14:]
        if ethertype == 0x0800 and len(ip) >= 20 and ip[0] >> 4 == 4:
            if ip[9] != 6:
                continue
            ihl = (ip[0] & 15) * 4
            if len(ip) < ihl + 20:
                continue
            source, target = socket.inet_ntop(socket.AF_INET, ip[12:16]), socket.inet_ntop(socket.AF_INET, ip[16:20])
        elif ethertype == 0x86DD and len(ip) >= 40 and ip[0] >> 4 == 6:
            if ip[6] != 6:
                continue
            ihl = 40
            source, target = socket.inet_ntop(socket.AF_INET6, ip[8:24]), socket.inet_ntop(socket.AF_INET6, ip[24:40])
        else:
            continue
        tcp = ip[ihl:]
        if len(tcp) < 20:
            continue
        sport, dport, seq, _, offset_flags, _ = struct.unpack_from("!HHIIBB", tcp, 0)
        tcp_length = ((offset_flags >> 4) & 15) * 4
        if tcp_length < 20 or len(tcp) < tcp_length:
            continue
        if sport != 5555 and dport != 5555:
            continue
        payload = tcp[tcp_length:]
        if not payload:
            continue
        server_to_client = sport == 5555
        client_host, client_port = (target, dport) if server_to_client else (source, sport)
        server_host, server_port = (source, sport) if server_to_client else (target, dport)
        key = (client_host, client_port, server_host, server_port)
        record = flows.setdefault(key, {"server": [], "client": [], "packets": 0})
        record["packets"] += 1
        record["server" if server_to_client else "client"].append((seq, payload))
    return [CapturedFlow(client_host, client_port, server_host, server_port,
                         _reassemble(record["server"]), _reassemble(record["client"]), record["packets"])
            for (client_host, client_port, server_host, server_port), record in sorted(flows.items())]


def _pcap_payload(path: Path) -> tuple[bytes, int]:
    stream, _, packets = _pcap_streams(path)
    return stream, packets


def _any_values(stream: bytes, type_name: bytes) -> list[bytes]:
    values = []
    for match in re.finditer(rb"type\.ankama\.com/" + type_name, stream):
        start = stream.rfind(b"\x0a", 0, match.start())
        if start < 0:
            continue
        try:
            type_len, cursor = _varint(stream, start + 1)
            cursor += type_len
            if stream[cursor] != 0x12:
                continue
            size, cursor = _varint(stream, cursor + 1)
            values.append(stream[cursor:cursor + size])
        except (IndexError, ValueError):
            continue
    return values


def _text(buf: bytes) -> list[str]:
    return [m.decode("utf-8", "replace") for m in re.findall(rb"[ -~]{4,}", buf)]


def _monster_members(buf: bytes) -> list[NetworkMember]:
    """Find nested MonsterInGroupInformation-shaped records.

    The generated client uses compact type aliases, so field names are not
    available in the wire data. A member has a plausible monster id in field
    1 and the still-unverified field 4. Walking nested messages keeps this
    parser independent of the exact generated class names.
    """
    found: list[NetworkMember] = []

    def walk(blob: bytes) -> None:
        fs = _fields(blob)
        # AstraBot's kzi mapping: wire 5=gid, wire 2=grade, wire 4=level.
        # The old parser treated wire 1/4 as id/grade, which explains the
        # bogus levels shown in the map UI.
        mid = next((_signed(v) for n, w, v in fs if n == 5 and w == 0), None)
        grade = next((_signed(v) for n, w, v in fs if n == 2 and w == 0), None)
        level = next((_signed(v) for n, w, v in fs if n == 4 and w == 0), None)
        if mid is not None and 10 <= mid <= 100000:
            meta = _MONSTER_CATALOG.get(mid, {})
            found.append(NetworkMember(mid, grade, meta.get("name"), meta.get("levels", []), level,
                                       _MONSTER_XP.get(mid, [])))
        for n, w, value in fs:
            if w == 2 and isinstance(value, bytes):
                walk(value)

    walk(buf)
    # Do not deduplicate: repeated identical members are the group size.
    return found


def _load_catalog() -> dict[int, dict[str, Any]]:
    path = Path(__file__).resolve().parents[1] / "data" / "monster_catalog.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return {int(m["id"]): m for m in raw.get("monsters", [])}
    except (OSError, ValueError, TypeError):
        return {}


_MONSTER_CATALOG = _load_catalog()


def _load_monster_xp() -> dict[int, list[int]]:
    """Read grade XP from the installed MonsterData asset, without OCR."""
    try:
        import UnityPy
        UnityPy.config.FALLBACK_UNITY_VERSION = "2022.3.0f1"
        bundle = Path("/Applications/Ankama/Dofus-dofus3/DofusContent/Content/Data/data_assets_monstersdataroot.asset.bundle")
        if not bundle.exists():
            return {}
        root = next(o for o in UnityPy.load(str(bundle)).objects if o.type.name == "MonoBehaviour").read_typetree()
        refs = {item["rid"]: item.get("data", {}) for item in root.get("references", {}).get("RefIds", [])}
        keys = root.get("objectsById", {}).get("m_keys", [])
        values = root.get("objectsById", {}).get("m_values", [])
        output: dict[int, list[int]] = {}
        for monster_id, value in zip(keys, values):
            data = refs.get(value.get("rid"), {})
            xp = [int(grade.get("xp", 0)) for grade in data.get("grades", [])]
            if any(xp):
                output[int(monster_id)] = xp
        return output
    except (ImportError, OSError, StopIteration, KeyError, TypeError, ValueError):
        return {}


_MONSTER_XP = _load_monster_xp()


def _fight_monsters(stream: bytes) -> list[NetworkMember]:
    """Extract monster fighter identity/grade from fight-show messages (jwj).

    The obfuscated type name is build-specific, but this capture's fight-show
    payload has a nested record with field 1 = monster template ID and field 4
    = one-based creature grade.
    """
    found: list[NetworkMember] = []
    def first_level(blob: bytes) -> int | None:
        for fn, fw, value in _fields(blob):
            if fn == 2 and fw == 0 and 1 <= value <= 300:
                return value
            if fw == 2 and isinstance(value, bytes):
                nested = first_level(value)
                if nested is not None:
                    return nested
        return None

    for value in _any_values(stream, b"jwj"):
        # FighterShow wraps the actor in field 1. Its field 2 is the
        # disposition (cell, direction, ...); field 3 is the fighter info.
        # In this capture disposition.field3 is the actual map cell.
        outer = _fields(value)
        actor_wrapper = next((v for n, w, v in outer if n == 1 and w == 2), b"")
        disposition = next((v for n, w, v in _fields(actor_wrapper) if n == 2 and w == 2), b"")
        fight_cell = next((v for n, w, v in _fields(disposition) if n == 3 and w == 0 and 0 <= v <= 559), None)
        def walk(blob: bytes, level_hint: int | None = None) -> None:
            fs = _fields(blob)
            mid = next((v for n, w, v in fs if n == 1 and w == 0 and 1000 <= v <= 100000), None)
            grade = next((v for n, w, v in fs if n == 4 and w == 0 and 1 <= v <= 10), None)
            if mid is not None and grade is not None:
                meta = _MONSTER_CATALOG.get(mid, {})
                found.append(NetworkMember(mid, grade, meta.get("name"), meta.get("levels", []), level_hint, fight_cell))
            sibling_level = level_hint
            for n, w, nested in fs:
                if n in (4, 6) and w == 2 and isinstance(nested, bytes):
                    candidate = first_level(nested)
                    if candidate is not None:
                        sibling_level = candidate
            for n, w, nested in fs:
                if w == 2 and isinstance(nested, bytes):
                    walk(nested, sibling_level)
        walk(value)
    # Keep individual fighters: a group can contain multiple monsters with the
    # same template and grade, but different cells (and sometimes levels).
    unique: dict[tuple[int, int | None, int | None, int | None], NetworkMember] = {}
    for member in found:
        unique[(member.monster_id, member.grade, member.cell, member.level_override)] = member
    return list(unique.values())


def _placement_moves(stream: bytes) -> list[int]:
    """Read client placement-cell requests (obfuscated alias jxb in this build)."""
    cells: list[int] = []
    for value in _any_values(stream, b"jxb"):
        cell = next((v for n, w, v in _fields(value) if n == 1 and w == 0 and 0 <= v <= 559), None)
        if cell is not None:
            cells.append(cell)
    return cells


def _fight_players(stream: bytes) -> list[NetworkPlayer]:
    """Extract positive-id player fighters from the same FighterShow messages."""
    out: list[NetworkPlayer] = []
    for value in _any_values(stream, b"jwj"):
        outer = _fields(value)
        actor = next((v for n, w, v in outer if n == 1 and w == 2), b"")
        af = _fields(actor)
        raw_id = next((v for n, w, v in af if n == 1 and w == 0), None)
        if raw_id is None:
            continue
        entity_id = _signed(raw_id)
        if entity_id <= 0:
            continue
        disposition = next((v for n, w, v in af if n == 2 and w == 2), b"")
        cell = next((v for n, w, v in _fields(disposition) if n == 3 and w == 0 and 0 <= v <= 559), None)
        texts = [t for t in _text(actor) if not t.startswith("type.ankama.com")]
        name = texts[0].rstrip("0") if texts else None
        out.append(NetworkPlayer(entity_id, name, cell))
    return out


def _fight_map_id(stream: bytes) -> int | None:
    """Return the tactical map id, never the role-play map id.

    ``kjt`` is ContextReadyRequest: field 1 is the ordinary role-play map and
    is sent for every context load. AstraBot waits for the fight-specific
    ``jnv``/FightMapInformationEvent before it starts combat. Current captures
    encode that tactical map id in wire field 3 (field 2 was an older build).
    ``jow`` remains a fallback while the fight context is live.
    """
    map_id: int | None = None
    in_fight = False
    for _, typ, value in _any_events(stream):
        fields = _fields(value)
        if typ == "kjp":  # ContextCreationEvent
            context = next((v for n, w, v in fields if n == 1 and w == 0), None)
            in_fight = context == 1
        elif typ == "jow" and in_fight:  # MapCurrentEvent
            # This is the path AstraBot actually uses: the combat context's
            # MapCurrentEvent replaces its current map before it renders the
            # local map asset.
            found = next((v for n, w, v in fields if n == 1 and w == 0 and v > 1_000_000), None)
            if found is not None:
                map_id = int(found)
        elif typ == "jnv" and in_fight:  # FightMapInformationEvent
            found = next((v for n, w, v in fields if n == 3 and w == 0 and v > 1_000_000), None)
            if found is None:
                found = next((v for n, w, v in fields if n == 2 and w == 0 and v > 1_000_000), None)
            if found is not None:
                map_id = int(found)
        elif typ == "jvk":  # FightMapInformationResponse fallback
            found = next((v for n, w, v in fields if n == 2 and w == 0 and v > 1_000_000), None)
            if found is not None:
                map_id = int(found)
        elif typ == "jwp":  # FightResultEvent; role-play context edge is not guaranteed.
            in_fight = False
    return map_id


def _character_stats(stream: bytes) -> NetworkCharacter:
    """Decode the latest role-play CharacterCharacteristicsEvent.

    ``krg`` is the current build's alias.  Its nested characteristic records
    identify AP as stat 1 and MP as stat 23; those IDs are also what the game
    uses in the fight characteristic list.  Scalar field numbers below are
    observed in the current 3.7 capture and deliberately remain isolated here
    so a build change cannot silently corrupt the dashboard.
    """
    latest: bytes | None = None
    characteristic_records: list[bytes] = []
    for _, typ, value in _any_events(stream):
        if typ == "krg":
            latest = value
            body = next((v for n, w, v in _fields(value) if n == 1 and w == 2), b"")
            characteristic_records.extend(record for n, w, record in _fields(body) if n == 1 and w == 2)
    outer = _fields(latest or b"")
    # The event wraps CharacterCharacteristicsInformations in field 1.
    fields = _fields(next((v for n, w, v in outer if n == 1 and w == 2), b""))
    ints = {n: _signed(v) for n, w, v in fields if w == 0}
    result = NetworkCharacter(
        # Astra's current obfuscated CharacterCharacteristics mapping: field
        # 8 is the current level floor, not the character's XP (field 11).
        experience=ints.get(11),
        experience_next=ints.get(2),
        experience_floor=ints.get(8),
    )
    # AstraBot's current mapping names the selection envelope ksb.  The
    # Success payload is field 1, then character id=3 and details=4.  (ksc
    # was an old alias and made every current character look anonymous.)
    for _, typ, value in _any_events(stream):
        if typ != "ksb":
            continue
        success = next((v for n, w, v in _fields(value) if n == 1 and w == 2), None)
        selected = next((v for n, w, v in _fields(success) if n == 1 and w == 2), None) if success else None
        if selected is None:
            continue
        sf = _fields(selected)
        result.entity_id = next((_signed(v) for n, w, v in sf if n == 3 and w == 0), result.entity_id)
        details = next((v for n, w, v in sf if n == 4 and w == 2), b"")
        df = _fields(details)
        result.level = next((_signed(v) for n, w, v in df if n == 3 and w == 0), result.level)
        names = [text for text in _text(details) if text and not text.startswith("type.ankama.com")]
        if names:
            result.name = names[-1].rstrip("0")
    # UpdateLifePointsEvent is a separate event, not fields 5/6 of the
    # characteristics packet (those are unrelated account values).  In the
    # Current live post-fight captures show field 1 as maximum life and
    # field 3 as current life: 146/99 followed by 146/109 as health recovers.
    # A fight result invalidates earlier health until another update arrives.
    for _, typ, value in _any_events(stream):
        if typ == "jwp":
            result.hp = None
            result.energy_points = None
        elif typ == "krg":
            body = next((v for n, w, v in _fields(value) if n == 1 and w == 2), b"")
            stats = {}
            for n, w, record in _fields(body):
                if n == 1 and w == 2:
                    stat_id, total = _characteristic_total(record)
                    if total is not None:
                        stats[0 if stat_id is None else stat_id] = total
            # The installed characteristics table identifies stat 29 as
            # current energy and stat 47 as maximum energy.
            if (energy := stats.get(29)) is not None and energy >= 0:
                result.energy_points = energy
            # Stat 0 (base max HP), 11 (vitality), and 97 (current HP
            # delta) are the same characteristic IDs as fight snapshots.
            # Require all three, since partial updates cannot establish HP.
            if all(key in stats for key in (0, 11, 97)):
                maximum = stats[0] + stats[11]
                current = maximum + stats[97]
                if maximum > 0 and 0 <= current <= maximum:
                    result.hp, result.hp_max = current, maximum
        elif typ == "kqo":
            life = {n: _signed(v) for n, w, v in _fields(value) if w == 0}
            maximum, current = life.get(1), life.get(3)
            if maximum is not None and current is not None and maximum > 0 and 0 <= current <= maximum:
                result.hp, result.hp_max = current, maximum
            else:
                result.hp = None
        elif typ == "kqp":
            result.level = next((_signed(v) for n, w, v in _fields(value) if n == 1 and w == 0), result.level)
    for record in characteristic_records:
        rf = _fields(record)
        stat_id = next((int(v) for a, b, v in rf if a == 2 and b == 0), None)
        if stat_id in COMBAT_CHARACTERISTICS:
            _, total = _characteristic_total(record)
            if total is not None:
                result.characteristics[COMBAT_CHARACTERISTICS[stat_id]] = total
        if stat_id not in (1, 23):
            continue
        # CharacterCharacteristic.value is nested field 1, field 4 in this
        # build.  A few records also carry a bonus in field 5; AP/MP use the
        # base value, so read the field-1 value only.
        value_blob = next((v for a, b, v in rf if a == 1 and b == 2), b"")
        value = next((int(v) for a, b, v in _fields(value_blob) if a == 4 and b == 0), None)
        if stat_id == 1:
            result.pa = value
        else:
            result.pm = value
    return result


def _storage_state(stream: bytes) -> dict[str, Any] | None:
    """Reduce storage events. Astra distinguishes banks by their slot limit."""
    storage = None
    objects: dict[int, dict[str, int]] = {}
    def item_from_wrapper(wrapper: bytes) -> dict[str, int] | None:
        blob = next((v for n, w, v in _fields(wrapper) if n == 1 and w == 2), None)
        if blob is None:
            return None
        fields = _fields(blob)
        values = {n: int(v) for n, w, v in fields if w == 0 and n in (3, 4, 5)}
        if not all(n in values for n in (3, 4, 5)):
            return None
        return {"quantity": values[3], "gid": values[4], "uid": values[5]}
    for offset, typ, value in _any_events(stream):
        fields = _fields(value)
        if typ == "jyf":
            exchange_type = next((int(v) for n, w, v in fields if n == 1 and w == 0), None)
            slots = next((int(v) for n, w, v in fields if n == 2 and w == 0), None)
            kind = "bank" if slots is not None and slots > 10_000 else "chest" if exchange_type == 18 else None
            storage = {"kind": kind, "exchange_type": exchange_type, "max_slots": slots,
                       "opened_offset": offset, "items_observed": False} if kind else None
            objects = {}
        elif typ in {"kbr", "jow"}:
            storage, objects = None, {}
        elif storage is not None and typ in {"irp", "iqz", "itn"}:
            wanted_field = 2 if typ == "irp" else 1
            if typ == "irp":
                objects = {}
                storage["items_observed"] = True
                storage["kamas"] = next((int(v) for n, w, v in fields if n == 1 and w == 0), 0)
            for n, wire, wrapper in fields:
                if n == wanted_field and wire == 2 and (item := item_from_wrapper(wrapper)) is not None:
                    objects[item["uid"]] = item
            storage["last_item_offset"] = offset
        elif storage is not None and typ in {"itf", "isl"}:
            uid_field = 1 if typ == "itf" else 2
            for n, wire, value in fields:
                if n == uid_field and wire == 0:
                    objects.pop(int(value), None)
                elif typ == "isl" and n == uid_field and wire == 2:
                    for uid in _packed_varints(value):
                        objects.pop(int(uid), None)
            storage["last_item_offset"] = offset
        elif storage is not None and typ == "keg":
            storage["weight_max"] = next((int(v) for n, w, v in fields if n == 1 and w == 0), None)
            storage["weight"] = next((int(v) for n, w, v in fields if n == 2 and w == 0), 0)
            storage["weight_offset"] = offset
    if storage is not None:
        storage["objects"] = list(objects.values())
    return storage


def _inventory_and_jobs(stream: bytes, *, profession_events: deque | None = None) -> tuple[NetworkInventory, list[NetworkJob]]:
    """Reduce inventory/jobs using AstraBot's current Dofus 3 mappings.

    These aliases are build-specific and intentionally isolated here.  The
    complete raw protocol event list remains available when Ankama changes a
    mapping, while the common fields are decoded without screenshots.
    """
    inventory = NetworkInventory()
    objects: dict[int, dict[str, Any]] = {}
    seen_gids: set[int] = set()
    jobs_by_id: dict[int, NetworkJob] = {}
    workshop_open = False
    has_craft_receipt = has_harvest_receipt = False

    def add_item(wrapper: bytes) -> None:
        # Inventory ObjectItem wrapper: item=1 and position=4.
        outer = _fields(wrapper)
        raw = next((v for n, w, v in outer if n == 1 and w == 2), b"")
        item = _fields(raw)
        values = {n: _signed(v) for n, w, v in item if w == 0}
        if 5 not in values:
            return
        effects = []
        for n, wire, effect in item:
            if n == 7 and wire == 2:
                stats = {a: _signed(v) for a, b, v in _fields(effect) if b == 0}
                if 10 in stats:
                    effects.append({"action": stats[10], "value": stats.get(5)})
        uid = values[5]
        obj = {"uid": uid, "quantity": values.get(3), "gid": values.get(4),
               "position": next((_signed(v) for n, w, v in outer if n == 4 and w == 0), 0),
               "effects": effects}
        objects.pop(uid, None)
        objects[uid] = obj
        if obj["gid"] is not None:
            seen_gids.add(obj["gid"])

    for offset, typ, value in _any_events(stream):
        fields = _fields(value)
        if typ in {"irl", "iqx", "isg"}:  # InventoryContent, ObjectAdded, ObjectsAdded
            if typ == "irl":
                inventory.observed = True
                inventory.kamas = next((_signed(v) for n, w, v in fields if n == 4 and w == 0), inventory.kamas)
                objects.clear()
            object_field = 1 if typ == "isg" else 2
            for n, wire, wrapper in fields:
                if n == object_field and wire == 2:
                    add_item(wrapper)
        elif typ == "iqq":  # InventoryWeightEvent
            inventory.weight = next((_signed(v) for n, w, v in fields if n == 1 and w == 0), inventory.weight)
            inventory.weight_max = next((_signed(v) for n, w, v in fields if n == 2 and w == 0), inventory.weight_max)
        elif typ == "ith":  # KamasUpdateEvent
            inventory.kamas = next((_signed(v) for n, w, v in fields if n == 1 and w == 0), inventory.kamas)
        elif typ == "iqn":  # ObjectMovementEvent: object UID=1, position=3.
            # Verified on the live equipment swap: (1=sword UID, 3=63),
            # followed by (1=knife UID, 3=1). Proto3 omits position zero.
            uid = next((_signed(v) for n, w, v in fields if n == 1 and w == 0), None)
            position = next((_signed(v) for n, w, v in fields if n == 3 and w == 0), 0)
            if uid in objects:
                objects[uid]["position"] = position
        elif typ in {"iqm", "iru"}:  # ObjectDeleted or ObjectsDeleted
            removed: set[int] = set()
            for n, wire, entry in fields:
                if n == 1 and wire == 0:
                    removed.add(_signed(entry))
                elif typ == "iru" and n == 1 and wire == 2:
                    removed.update(_signed(uid) for uid in _packed_varints(entry))
            for uid in removed:
                objects.pop(uid, None)
        elif typ in {"irx", "irq"}:  # ObjectQuantity or ObjectsQuantity
            object_field = 3 if typ == "irx" else 1
            for n, wire, entry in fields:
                if n != object_field or wire != 2:
                    continue
                values = {a: _signed(v) for a, b, v in _fields(entry) if b == 0}
                uid = values.get(3)
                if uid in objects:
                    objects[uid]["quantity"] = max(0, values.get(1, 0))
        elif typ == "ipz":  # JobExperiencesUpdateEvent: repeated JobExperience
            updates = []
            for n, w, blob in fields:
                if n != 1 or w != 2:
                    continue
                jf = {a: _signed(v) for a, b, v in _fields(blob) if b == 0}
                if jf.get(5, 0) <= 0 or jf.get(1, 0) <= 0:
                    continue
                job = NetworkJob(
                    job_id=jf[5], level=jf[1], xp=jf.get(2, 0), xp_floor=jf.get(3, 0),
                    xp_next=jf.get(6) or None, update_offset=offset,
                )
                jobs_by_id[job.job_id] = job
                updates.append({"job_id": job.job_id, "level": job.level, "xp": job.xp})
            if profession_events is not None and updates:
                profession_events.append({"kind": "xp", "offset": offset, "jobs": updates})
        elif profession_events is not None:
            if typ == "jyz":
                workshop_open = True
            elif typ in {"jow", "kbr"}:
                workshop_open = False
                if has_craft_receipt or (typ == "jow" and has_harvest_receipt):
                    profession_events.append({"kind": "boundary", "offset": offset,
                                              "scope": "map" if typ == "jow" else "workshop"})
                has_craft_receipt = False
                if typ == "jow":
                    has_harvest_receipt = False
            elif typ in {"isz", "irh"}:
                # The bonus variant publishes the bonus separately. The bag
                # stock increases by base + bonus in the recorded harvests.
                values = {n: _signed(v) for n, w, v in fields if w == 0}
                gid = values.get(3 if typ == "isz" else 2, 0)
                base = values.get(2 if typ == "isz" else 3, 0)
                bonus = values.get(1, 0) if typ == "irh" else 0
                if gid > 0 and base > 0 and bonus >= 0:
                    has_harvest_receipt = True
                    profession_events.append({"kind": "gather", "offset": offset, "item_id": gid,
                                              "quantity": base + bonus, "bonus_quantity": bonus})
            elif typ == "kco" and workshop_open:
                receipt = _craft_result(fields, offset)
                if receipt["result_code"] == 2 and receipt["item_id"]:
                    has_craft_receipt = True
                    profession_events.append({"kind": "craft", "offset": offset,
                                              "item_id": receipt["item_id"], "quantity": 1})
    inventory.objects = list(objects.values())
    inventory.seen_gids = sorted(seen_gids)
    return inventory, list(jobs_by_id.values())


def _craft_result(fields, offset):
    """Decode either a bare result GID or the nested result object."""
    item_id = next((int(v) for n, w, v in fields if n == 3 and w == 0), None)
    description = next((v for n, w, v in fields if n == 2 and w == 2), None)
    if item_id is None and description is not None:
        wrapper = _fields(description)
        obj = next((v for n, w, v in wrapper if n == 4 and w == 2), None)
        if obj is None:
            obj = next((v for n, w, v in wrapper if n == 1 and w == 2), None)
        if obj is not None:
            item_id = next((int(v) for n, w, v in _fields(obj) if n == 4 and w == 0), None)
    return {"result_code": next((int(v) for n, w, v in fields if n == 1 and w == 0), 0),
            "item_id": item_id, "offset": offset}


def _craft_state(stream: bytes) -> dict[str, Any] | None:
    """Track the workshop lifecycle using Astra's current exchange aliases."""
    craft: dict[str, Any] | None = None
    ingredient_slots: dict[int, dict[str, int]] = {}
    for offset, typ, value in _any_events(stream):
        fields = _fields(value)
        if typ == "jyz":
            skill = next((int(v) for n, w, v in fields if n == 1 and w == 0), None)
            craft = {"active": True, "skill_id": skill, "opened_offset": offset}
            ingredient_slots = {}
        elif typ == "jzg" and craft is not None:
            craft["count"] = next((int(v) for n, w, v in fields if n == 1 and w == 0), 0)
        elif typ in {"kch", "kdr"} and craft is not None:
            # Added or modified workshop ingredient slots.
            # In the recorded bread craft field 3 wraps an ObjectItem in 1;
            # its quantity/GID are fields 3/4 in this client build.
            changed = False
            for n, wire, wrapped in fields:
                if n != 3 or wire != 2:
                    continue
                obj = next((v for a, b, v in _fields(wrapped) if a == 1 and b == 2), None)
                if obj is None:
                    continue
                parts = _fields(obj)
                gid = next((int(v) for a, b, v in parts if a == 4 and b == 0), None)
                quantity = next((int(v) for a, b, v in parts if a == 3 and b == 0), None)
                uid = next((int(v) for a, b, v in parts if a == 5 and b == 0), None)
                if gid is not None and quantity is not None:
                    # Each packet can update just one slot, rather than
                    # replacing the complete ingredient list.
                    key = uid if uid is not None else -gid
                    if quantity:
                        ingredient_slots[key] = {"gid": gid, "quantity": quantity}
                    else:
                        ingredient_slots.pop(key, None)
                    changed = True
            if changed:
                craft["ingredients"] = list(ingredient_slots.values())
                craft["ingredients_offset"] = offset
        elif typ in {"jxz", "kcx"} and craft is not None:
            uid_field = 2 if typ == "jxz" else 3
            for n, wire, value in fields:
                if n == uid_field and wire == 0:
                    ingredient_slots.pop(int(value), None)
                elif typ == "jxz" and n == uid_field and wire == 2:
                    for uid in _packed_varints(value):
                        ingredient_slots.pop(int(uid), None)
            craft["ingredients"] = list(ingredient_slots.values())
            craft["ingredients_offset"] = offset
        elif typ == "kco" and craft is not None:
            craft["last_result"] = _craft_result(fields, offset)
        elif typ in {"kbr", "jow"}:
            craft = None
    return craft


def _roleplay_npc_id(info: bytes) -> int | None:
    # Current 3.7 layout: role-play oneof 1, static NPC variant 4,
    # template ID 7. Other actor-information branches contain look data.
    role_play = next((v for n, w, v in _fields(info) if n == 1 and w == 2), b"")
    static = next((v for n, w, v in _fields(role_play) if n == 4 and w == 2), b"")
    return next((int(v) for n, w, v in _fields(static) if n == 7 and w == 0 and v > 0), None)


def _actor_record(actor: bytes) -> dict[str, Any] | None:
    """Normalize a role-play actor without using the sign of its ID as type."""
    fields = _fields(actor)
    raw_id = next((v for n, w, v in fields if n == 1 and w == 0), None)
    if raw_id is None:
        return None
    actor_id = _signed(raw_id)
    disposition = next((v for n, w, v in fields if n == 2 and w == 2), b"")
    df = _fields(disposition)
    cell = next((v for n, w, v in df if n == 3 and w == 0 and 0 <= v <= 559), None)
    info = next((v for n, w, v in fields if n == 3 and w == 2), b"")
    kind, _ = _actor_role(actor)
    metadata: dict[str, Any] = {"raw_info": info.hex()} if info else {}
    if kind == "monster_group":
        # Keep only JSON-safe member data in the normalized event.  The final
        # map snapshot is then sufficient to rebuild groups without leaking a
        # same-ID actor from an older map.
        metadata["members"] = [{
            "monster_id": member.monster_id,
            "raw_field_4": member.raw_field_4,
            "name": member.name,
            "levels": member.levels,
            "level_override": member.level_override,
            "xp_levels": member.xp_levels,
        } for member in _monster_members(info)]
    if kind == "npc":
        npc_id = _roleplay_npc_id(info)
        if npc_id is not None:
            metadata["npc_id"] = npc_id
    names = [s for s in _text(actor) if not s.startswith("type.ankama.com")]
    name: str | None = names[0] if kind == "player" and names else ("Friendly NPC" if kind == "npc" else None)
    return {"entity_id": actor_id, "cell": cell, "name": name, "kind": kind,
            "metadata": metadata}


def _actor_role(actor: bytes) -> tuple[str, bytes | None]:
    """Classify the obfuscated role-play actor by its decoded payload.

    AstraBot deserializes the generated oneof and checks
    ``monster_group_actor`` versus ``npc_actor``.  This lightweight parser
    does not have its generated obfuscation map, but the two variants still
    differ structurally: only MonsterGroupStaticInformation contains the
    repeated MonsterInGroupInformation records decoded by ``_monster_members``.
    """
    fields = _fields(actor)
    raw_id = next((v for n, w, v in fields if n == 1 and w == 0), None)
    if raw_id is None:
        return "unknown", None
    actor_id = _signed(raw_id)
    if actor_id > 0:
        return "player", None
    info = next((v for n, w, v in fields if n == 3 and w == 2), b"")
    if _roleplay_npc_id(info) is not None:
        return "npc", info
    return ("monster_group", info) if _monster_members(info) else ("npc", info)


def _map_obstacle(blob: bytes) -> dict[str, Any] | None:
    """Decode current-build joj (state=1, cell=2), including proto3 defaults."""
    fields = _fields(blob)
    if any(w != 0 or n not in (1, 2) for n, w, _ in fields):
        return None
    state = next((v for n, _, v in fields if n == 1), 0)
    cell = next((v for n, _, v in fields if n == 2), 0)
    if state not in (0, 1) or not 0 <= cell < 560:
        return None
    return {"cell": int(cell), "closed": state == 1}


def _map_events(stream: bytes) -> tuple[int | None, list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Decode the role-play map envelope into stable, lossless-ish records.

    jnj/jns/etc. are obfuscated aliases in the current client build. The
    reducer consumes these records; it never needs to know the aliases.
    """
    map_id: int | None = None
    events: list[dict[str, Any]] = []
    interactives: list[dict[str, Any]] = []
    stated: list[dict[str, Any]] = []
    roleplay_map_current = False

    def stated_record(blob: bytes, offset: int) -> dict[str, Any] | None:
        """Current-build StatedElement mapping, confirmed against map snapshots."""
        ef = _fields(blob)
        element_id = next((v for a, b, v in ef if a == 3 and b == 0), None)
        if element_id is None:
            return None
        cell = next((v for a, b, v in ef if a == 4 and b == 0 and 0 <= v <= 559), None)
        # Current lfv: field 2 is on_current_map, while field 5 is state.
        # State is a non-optional proto3 scalar, so omitted field 5 means 0.
        state = next((v for a, b, v in ef if a == 5 and b == 0), 0)
        on_map = next((v for a, b, v in ef if a == 2 and b == 0), 0)
        return {"id": int(element_id), "cell": cell, "state": int(state),
                "on_current_map": bool(on_map),
                "_offset": offset, "metadata": {"raw": blob.hex()}}

    def interactive_record(blob: bytes, offset: int) -> dict[str, Any] | None:
        """Current-build InteractiveElement mapping, confirmed against jnj."""
        ef = _fields(blob)
        element_id = next((v for a, b, v in ef if a == 6 and b == 0), None)
        if element_id is None:
            return None
        skills: list[int] = []
        skill_instances: list[dict[str, int | None]] = []
        for a, b, skill_blob in ef:
            if a != 5 or b != 2:
                continue
            # Astra's InteractiveElementSkill mapping: field 1 is the
            # ephemeral skill_instance_uid used by InteractiveUseRequest;
            # field 3 is the static skill_id used to resolve the resource.
            parts = {q: int(v) for q, r, v in _fields(skill_blob) if r == 0}
            skill = parts.get(3)
            instance_uid = parts.get(1)
            if skill is not None:
                skills.append(skill)
                skill_instances.append({"skill_id": skill, "skill_instance_uid": instance_uid,
                                        "name_id": parts.get(2)})
        element_type = next((v for a, b, v in ef if a == 4 and b == 0), None)
        # lcv.gcbl is a non-optional proto3 boolean. A missing field is
        # therefore false, not unknown: an enabled skill on an off-map
        # element must not be treated as a clickable resource.
        on_map = next((v for a, b, v in ef if a == 2 and b == 0), 0)
        return {"id": int(element_id), "cell": None, "type_id": element_type, "skills": skills,
                "skill_instances": skill_instances,
                "available": bool(on_map),
                "_offset": offset, "metadata": {"raw": blob.hex()}}

    for offset, typ, value in _any_events(stream):
        fs = _fields(value)
        if typ == "jnj":
            roleplay_map_current = True
            map_id = next((v for n, w, v in fs if n == 10 and w == 0 and v > 1000000), map_id)
            actors = [_actor_record(v) for n, w, v in fs if n == 3 and w == 2]
            actors = [a for a in actors if a]
            for n, w, blob in fs:
                if n == 2 and w == 2:
                    # Obfuscated StatedElement: 3=element id, 4=cell,
                    # 2=on-current-map, 5=state. This is the authoritative
                    # ready/used state AstraBot joins to an InteractiveElement.
                    record = stated_record(blob, offset)
                    if record is not None:
                        stated.append(record)
            for n, w, blob in fs:
                if n == 7 and w == 2:
                    # Obfuscated InteractiveElement: 6=element id, 4=type,
                    # 5=repeated skills (skill id is nested field 3),
                    # 2=on-current-map.
                    record = interactive_record(blob, offset)
                    if record is not None:
                        interactives.append(record)
            events.append({"kind": "map_snapshot", "type": typ, "offset": offset,
                           "map_id": map_id, "actors": actors,
                           "obstacles": [obstacle for n, w, blob in fs if n == 4 and w == 2
                                         if (obstacle := _map_obstacle(blob)) is not None]})
        elif typ == "kjp" and next((v for n, w, v in fs if n == 1 and w == 0), 0) == 1:
            # Fight updates belong to the combat map, even if role-play resumes
            # later. Require another role-play snapshot to restore association.
            roleplay_map_current = False
            events.append({"kind": "roleplay_map_invalidated", "type": typ, "offset": offset})
        elif typ == "jpn" and roleplay_map_current:
            events.append({"kind": "obstacle_update", "type": typ, "offset": offset,
                           "obstacles": [obstacle for n, w, blob in fs if n == 2 and w == 2
                                         if (obstacle := _map_obstacle(blob)) is not None]})
        elif typ == "jns":
            actors = [_actor_record(v) for n, w, v in fs if n == 1 and w == 2]
            actors = [a for a in actors if a]
            events.append({"kind": "actors_snapshot", "type": typ, "offset": offset, "actors": actors})
        elif typ == "jnz":
            path_blob = next((v for n, w, v in fs if n == 1 and w == 2), b"")
            path = [c for c in _packed_varints(path_blob) if 0 <= c <= 559]
            actor = next((_signed(v) for n, w, v in fs if n == 4 and w == 0), None)
            events.append({"kind": "movement", "type": typ, "offset": offset, "actor_id": actor,
                           "path_cells": path, "start_cell": path[0] if path else None,
                           "end_cell": path[-1] if path else None})
        elif typ == "kjz":
            element_id = next((_signed(v) for n, w, v in fs if n == 1 and w == 0), None)
            events.append({"kind": "element_removed", "type": typ, "offset": offset, "element_id": element_id})
        elif typ in {"its", "itu", "itw", "itx"}:
            # AstraBot listens for these lifecycle messages after the initial
            # map snapshot.  Keep the snapshot current as a resource is used,
            # disabled, or becomes available again.
            candidates = [blob for _, wire, blob in fs if wire == 2]
            records = [stated_record(blob, offset) for blob in candidates] if typ in {"itu", "itw"} else [interactive_record(blob, offset) for blob in candidates]
            records = [record for record in records if record is not None]
            target = stated if typ in {"itu", "itw"} else interactives
            for record in records:
                target[:] = [old for old in target if old.get("id") != record["id"]]
                target.append(record)
            events.append({"kind": "stated_update" if typ in {"itu", "itw"} else "interactive_update",
                           "type": typ, "offset": offset, "elements": records})
        elif typ in {"itv", "itt", "ity"}:
            # Each lifecycle event has its own obfuscated field layout.
            # In particular ity field 1 is a repeated auxiliary value, not
            # the element ID: Astra maps fields 2 and 3 to element and skill.
            ints = {n: _signed(v) for n, w, v in fs if w == 0}
            events.append({"kind": {"itv": "interactive_used", "itt": "interactive_ended", "ity": "interactive_error"}[typ],
                           "type": typ, "offset": offset, "element_id": ints.get(2 if typ == "ity" else 1),
                           "duration": ints.get(3) if typ == "itv" else None,
                           "actor_id": ints.get(4) if typ == "itv" else None,
                           "skill_id": ints.get(5) if typ == "itv" else ints.get(2) if typ == "itt" else None,
                           "skill_instance_uid": ints.get(3) if typ == "ity" else None})
        elif typ == "kaz":
            # AstraBot's current mapping resolves kaz as
            # ExchangeRequestedTradeEvent: exchange_type=1, target_id=2,
            # source_id=3.  Keep this separate from voluntary NPC/bank dialog.
            ints = {n: _signed(v) for n, w, v in fs if w == 0}
            events.append({"kind": "trade_requested", "type": typ, "offset": offset,
                           "exchange_type": ints.get(1), "target_id": ints.get(2),
                           "source_id": ints.get(3)})
        elif typ == "kbr":
            # ExchangeLeaveEvent closes either a rejected player trade or a
            # voluntarily opened exchange; the interruption policy owns the
            # account-scoped distinction.
            ints = {n: _signed(v) for n, w, v in fs if w == 0}
            events.append({"kind": "exchange_left", "type": typ, "offset": offset,
                           "dialog_type": ints.get(1), "success": bool(ints.get(2, 0))})
    return map_id, events, interactives, stated


def _any_events(stream: bytes, packet_type: bytes | None = None, *, complete_only: bool = False,
                after_offset: int = -1) -> list[tuple[int, str, bytes]]:
    """Return typed Any payloads in wire order, retaining their stream offset."""
    out: list[tuple[int, str, bytes]] = []
    alias = rb"([A-Za-z0-9]+)" if packet_type is None else b"(" + re.escape(packet_type) + rb")(?![A-Za-z0-9])"
    pattern = re.compile(rb"type\.ankama\.com/" + alias)
    for match in pattern.finditer(stream, max(0, after_offset + 1)):
        start = stream.rfind(b"\x0a", 0, match.start())
        if start <= after_offset:
            continue
        try:
            type_len, cursor = _varint(stream, start + 1)
            cursor += type_len
            if stream[cursor] != 0x12:
                continue
            size, cursor = _varint(stream, cursor + 1)
            if complete_only and cursor + size > len(stream):
                continue
            out.append((start, match.group(1).decode("ascii"), stream[cursor:cursor + size]))
        except (IndexError, ValueError):
            continue
    return out


def _fight_cast_requests(stream: bytes, *, current_build: bool = False) -> list[dict[str, int]]:
    requests = deque(maxlen=24)
    alias, spell_field = (b"jtw", 3) if current_build else (b"jsr", 1)
    for offset, _, value in _any_events(stream, alias, complete_only=True):
        fields = {n: raw for n, w, raw in _fields(value) if w == 0}
        spell_id, cell = fields.get(spell_field), fields.get(2, 0)
        if spell_id and 0 <= cell < 560:
            requests.append({"offset": offset, "spell_id": spell_id, "cell": cell})
    return list(requests)


def _movement_request_offset_38(stream: bytes) -> int | None:
    if not stream:
        return None
    # GameMapMovementRequest carries the map in field 2 and the packed
    # path in field 3. The same request is used in and out of combat.
    return max((offset for offset, _, blob in _any_events(stream, b"jsr", complete_only=True)
                if any((n, w) == (3, 2) and value for n, w, value in _fields(blob))), default=-1)


def _fighter_position(value: bytes) -> dict[str, Any] | None:
    """Decode the invariant ActorPositionInformation envelope.

    Astra uses this same message for FighterShow, FighterRefresh and
    FightSynchronize.  The payload names are obfuscated, but its wire fields
    are stable: actor id=1, disposition=2, actor information=3.
    """
    fields = _fields(value)
    actor_id = next((_signed(v) for n, w, v in fields if n == 1 and w == 0), None)
    if actor_id is None:
        return None
    disposition = next((v for n, w, v in fields if n == 2 and w == 2), b"")
    dfields = _fields(disposition)
    cell = next((v for n, w, v in dfields if n == 2 and w == 0 and 0 <= v <= 559), None)
    if cell is None:  # retained captures from the previous build
        cell = next((v for n, w, v in dfields if n == 3 and w == 0 and 0 <= v <= 559), None)
    item: dict[str, Any] = {"id": int(actor_id), "alive": True}
    if cell is not None:
        item["cell"] = int(cell)
    # These inner wire numbers are the current obfuscated build numbers
    # already verified by the original FighterShow reducer below.  Reading
    # them here means a FightSynchronize is just as informative as a Show.
    actor_info = next((v for n, w, v in fields if n == 3 and w == 2), b"")
    fighter_info = next((v for n, w, v in _fields(actor_info) if n == 4 and w == 2), b"")
    fif = _fields(fighter_info)
    # Disposition field 4 is the actor's facing direction (0..7), not
    # their team.  The current SpawnInformation has alive=1, team=2;
    # proto3 omits team 0 for the challenger.  Only default to zero when
    # the spawn envelope itself was actually present.
    spawn = next((v for n, w, v in fif if n == 8 and w == 2), None)
    if spawn is not None:
        item["team"] = next((_signed(v) for n, w, v in _fields(spawn) if n == 2 and w == 0), 0)
    stats_blob = next((v for n, w, v in fif if n == 7 and w == 2), b"")
    stats: dict[int, int] = {}
    for n, w, blob in _fields(stats_blob):
        if n != 4 or w != 2:
            continue
        characteristic = next((_signed(v) for x, ww, v in _fields(blob) if x == 2 and ww == 0), 0)
        total = 0
        for x, ww, nested in _fields(blob):
            if x == 3 and ww == 2:
                total += next((_signed(v) for _, www, v in _fields(nested) if www == 0), 0)
            elif x in (1, 5) and ww == 2:
                total += sum(_signed(v) for _, www, v in _fields(nested) if www == 0)
        stats[characteristic] = total
    if stats:
        item["characteristics"] = {name: stats[key] for key, name in COMBAT_CHARACTERISTICS.items() if key in stats}
        max_hp = stats.get(0)
        if max_hp is not None:
            item["hp_max"] = max_hp + stats.get(11, 0)
            item["hp"] = max(0, item["hp_max"] + stats.get(97, 0))
        if 1 in stats:
            item["pa"] = stats[1]
        if 23 in stats:
            item["pm"] = stats[23]
        if SHIELD_CHARACTERISTIC in stats:
            item["shield_points"] = max(0, stats[SHIELD_CHARACTERISTIC])
    named = next((v for n, w, v in fif if n == 5 and w == 2), b"")
    name = next((v.decode("utf-8", "replace") for n, w, v in _fields(named) if n == 4 and w == 2), None)
    if name:
        item["name"] = name
    ai = next((v for n, w, v in fif if n == 6 and w == 2), b"")
    monster = next((v for n, w, v in _fields(ai) if n in (1, 3) and w == 2), b"")
    monster_fields = _fields(monster)
    monster_id = next((_signed(v) for n, w, v in monster_fields if n == 1 and w == 0), None)
    if monster_id is not None:
        monster_id = next((_signed(v) for n, w, v in monster_fields if n == 3 and w == 0), monster_id)
        meta = _MONSTER_CATALOG.get(monster_id, {})
        item["monster_id"] = monster_id
        item["name"] = meta.get("name", f"Monster {monster_id}")
        item["grade"] = next((_signed(v) for n, w, v in monster_fields if n == 1 and w == 0), None)
        item["level"] = next((_signed(v) for n, w, v in monster_fields if n == 2 and w == 0), None)
    return item


def _summoned_fighter(value: bytes) -> dict[str, Any] | None:
    """Decode the fighter carried by the combat summon effect (field 12).

    In the recorded build: effect.2.1 is the summoned fighter, whose
    field 5 contains spawn info and its field 3 actor disposition. The team
    comes from the spawn information, not the caster's assumed allegiance.
    """
    wrapper = next((v for n, w, v in _fields(value) if n == 2 and w == 2), b"")
    info = next((v for n, w, v in _fields(wrapper) if n == 1 and w == 2), b"")
    spawn = next((v for n, w, v in _fields(info) if n == 5 and w == 2), None)
    if spawn is None:
        return None
    position = next((v for n, w, v in _fields(spawn) if n == 3 and w == 2), b"")
    fighter = _fighter_position(position)
    if fighter is None or fighter.get("cell") is None:
        return None
    fighter["team"] = next((_signed(v) for n, w, v in _fields(spawn) if n == 2 and w == 0), 0)
    fighter["summoned"] = True
    stats = next((v for n, w, v in _fields(info) if n == 2 and w == 2), b"")
    owner = next((_signed(v) for n, w, v in _fields(stats) if n == 3 and w == 0), None)
    if owner is not None:
        fighter["summoner_id"] = owner
    identity = next((v for n, w, v in _fields(info) if n == 1 and w == 2), b"")
    monster = next((v for n, w, v in _fields(identity) if n == 3 and w == 2), b"")
    monster_fields = {n: v for n, w, v in _fields(monster) if w == 0}
    if (monster_id := monster_fields.get(5)) is not None and monster_id > 0:
        fighter["monster_id"] = monster_id
        fighter["name"] = _MONSTER_CATALOG.get(monster_id, {}).get("name", f"Monster {monster_id}")
        if monster_fields.get(1):
            fighter["grade"] = monster_fields[1]
    characteristics = {
        stat_id or 0: total for n, w, v in _fields(stats) if n == 4 and w == 2
        for stat_id, total in [_characteristic_total(v)] if total is not None
    }
    if characteristics:
        fighter["characteristics"] = {name: characteristics[key] for key, name in COMBAT_CHARACTERISTICS.items()
                                         if characteristics.get(key) is not None}
        for stat, key in ((1, "pa"), (23, "pm")):
            if characteristics.get(stat) is not None:
                fighter[key] = characteristics[stat]
        if (hp := characteristics.get(0)) is not None:
            fighter["hp_max"] = hp + (characteristics.get(11) or 0)
            fighter["hp"] = max(0, fighter["hp_max"] + (characteristics.get(97) or 0))
        if SHIELD_CHARACTERISTIC in characteristics:
            fighter["shield_points"] = max(0, characteristics[SHIELD_CHARACTERISTIC])
    return fighter


def _fight_result_rewards(value: bytes) -> list[dict[str, Any]]:
    """Decode player result entries and the current build's grouped loot.

    Captures show result field 4 -> fighter field 2 / loot field 3. Loot
    field 1 contains groups; group field 4 matches a monster definition ID,
    while groups without it are unattributed. Keep other group fields as
    opaque data rather than claiming they contain no rewards.
    """
    entries = []
    for number, wire, blob in _fields(value):
        if number != 4 or wire != 2:
            continue
        fields = _fields(blob)
        fighter = next((v for n, w, v in fields if n == 2 and w == 2), None)
        if fighter is None:
            continue
        actor = next((_signed(v) for n, w, v in _fields(fighter) if n == 5 and w == 0), None)
        if actor is None:
            continue
        loot = next((v for n, w, v in fields if n == 3 and w == 2), b"")
        groups = []
        for n, w, group in _fields(loot):
            if n != 1 or w != 2:
                continue
            gf = _fields(group)
            source = next((int(v) for a, b, v in gf if a == 4 and b == 0), None)
            items, unknown = [], []
            for a, b, item in gf:
                if a == 3 and b == 2:
                    parts = _fields(item)
                    gid = next((int(v) for c, d, v in parts if c == 3 and d == 0), None)
                    quantity = next((int(v) for c, d, v in parts if c == 1 and d == 0), None)
                    if gid is not None and quantity is not None and quantity > 0:
                        items.append({"item_id": gid, "quantity": quantity})
                    else:
                        unknown.append({"field": a, "raw_hex": item.hex()})
                elif a in (1, 2) and b == 2:
                    unknown.append({"field": a, "raw_hex": item.hex()})
            groups.append({"source_monster_id": source, "items": items, "unparsed": unknown})
        reward_entry = {"actor_id": actor,
                        "outcome": next((int(v) for n, w, v in fields if n == 1 and w == 0), 0),
                        "kamas": next((int(v) for n, w, v in _fields(loot) if n == 2 and w == 0), 0),
                        "groups": groups}
        # lis.liq.lim.lik.lih: player=3, additional=1, XP data=1.
        # The generated Astra mapping labels field 6 as fight XP, but real
        # captures show it is the next-level floor. Field 8 is the fight gain:
        # consecutive captures had totals 52698 -> 52919 and field 8 = 221.
        player = next((v for n, w, v in _fields(fighter) if n == 3 and w == 2), None)
        if player is not None:
            for n, w, additional in _fields(player):
                if n != 1 or w != 2:
                    continue
                xp_blob = next((v for a, b, v in _fields(additional) if a == 1 and b == 2), None)
                if xp_blob is None:
                    continue
                xp_fields = _fields(xp_blob)
                delta = next((_signed(v) for a, b, v in xp_fields if a == 8 and b == 0), None)
                shown = next((bool(v) for a, b, v in xp_fields if a == 9 and b == 0), False)
                if delta is not None and delta >= 0:
                    reward_entry["experience_fight_delta"] = delta
                elif shown:
                    reward_entry["experience_fight_delta"] = 0
                break
        entries.append(reward_entry)
    return entries


def _challenge_record(blob: bytes) -> dict[str, Any] | None:
    """Decode the observed challenge record; IDs and bonuses are protocol facts."""
    fields = _fields(blob)
    scalars = {n: _signed(v) for n, w, v in fields if w == 0}
    ident = scalars.get(2)
    if ident is None or ident <= 0:
        return None
    targets = []
    for n, w, value in fields:
        if n != 5 or w != 2:
            continue
        target = {a: _signed(v) for a, wire, v in _fields(value) if wire == 0 and a in (1, 5)}
        targets.append({"actor_id": target.get(1), "cell": target.get(5)})
    return {"id": ident, "state": scalars.get(1, 0), "drop_bonus": scalars.get(3, 0),
            "xp_bonus": scalars.get(4, 0), "targets": targets}


# Persistent stat effects carried by the fight-effect packet, not point-spend
# events. Values are signed here so their additions and removals are symmetric.
FIGHT_BUFF_STATS = {
    111: ("pa", 1), 168: ("pa", -1), 1079: ("pa", -1),
    128: ("pm", 1), 169: ("pm", -1), 1080: ("pm", -1),
    117: ("range", 1), 136: ("range", 1), 116: ("range", -1),
    138: ("power", 1), 186: ("power", -1), 112: ("damage", 1), 145: ("damage", -1),
    115: ("critical_hit", 1), 171: ("critical_hit", -1),
    118: ("strength", 1), 157: ("strength", -1), 119: ("agility", 1), 154: ("agility", -1),
    123: ("chance", 1), 152: ("chance", -1), 126: ("intelligence", 1), 155: ("intelligence", -1),
    752: ("evade", 1), 754: ("evade", -1), 753: ("tackle", 1), 755: ("tackle", -1),
}


def _fight_buff(value: bytes) -> dict[str, Any] | None:
    wrapper = next((v for n, w, v in _fields(value) if n == 1 and w == 2), b"")
    fields = _fields(wrapper)
    payload = next((v for n, w, v in fields if n == 1 and w == 2), b"")
    detail = {n: _signed(v) for n, w, v in _fields(payload) if w == 0}
    header = {n: _signed(v) for n, w, v in fields if w == 0}
    if not {5, 8, 16} <= detail.keys() or 2 not in header:
        return None
    effect, amount = header[2], detail.get(1, detail.get(10))
    buff: dict[str, Any] = {"id": detail[5], "target_id": detail[8], "source": header.get(3),
                            "spell_id": detail[16], "effect_id": effect}
    if effect in FIGHT_BUFF_STATS and amount is not None:
        stat, sign = FIGHT_BUFF_STATS[effect]
        buff["stats"] = {stat: sign * abs(amount)}
    elif effect in {1020, 1039, 1040} and amount is not None and amount > 0:
        if effect == 1040:
            buff["shield"] = amount
        else:
            buff["shield_percent"] = amount
    elif effect in {280, 281, 293} and detail.get(1) is not None:
        buff.update(value=detail[1], modified_spell_id=detail.get(10))
    elif effect == 950 and amount is not None and amount > 0:
        buff["state"] = amount
    elif effect == 951 and amount is not None and amount > 0:
        buff["removed_state"] = amount
    return buff


def _fight_events(stream: bytes) -> list[dict[str, Any]]:
    """Keep a conservative, wire-ordered event trace while aliases are decoded.

    Field meanings are intentionally labelled as protocol hints rather than names;
    this gives the UI a lossless timeline without pretending an obfuscated alias is
    fully decoded.
    """
    events: list[dict[str, Any]] = []
    current_turn: int | None = None
    for offset, typ, value in _any_events(stream):
        if typ not in {"kjp", "kjl", "kjq", "kjz", "jnv", "jvk", "jxk", "jnz", "jwj", "jwi", "juo", "jpn", "jwh", "jwp", "jvj", "jvi", "juh", "juu", "jup", "jxm", "jww", "jxi", "jsq", "jsy", "jtk", "kue", "ktm", "ktl", "kth", "ktp", "ktk"}:
            continue
        fs = _fields(value)
        event: dict[str, Any] = {"offset": offset, "type": typ}
        ints = [(n, _signed(v)) for n, w, v in fs if w == 0]
        if typ in {"kue", "ktm", "ktl", "kth", "ktp"}:
            field = {"kue": 4, "ktm": 2, "ktl": 1, "kth": 1, "ktp": 1}[typ]
            event["kind"] = {"kue": "challenge_proposals", "ktm": "challenge_added", "ktl": "challenge_list",
                             "kth": "challenge_selected", "ktp": "challenge_targets"}[typ]
            event["challenges"] = [item for n, w, blob in fs if n == field and w == 2
                                   if (item := _challenge_record(blob)) is not None]
            if typ == "kue":
                event["timer"] = next((v for n, v in ints if n == 3), None)
        elif typ == "ktk":
            event["kind"] = "challenge_result"
            event["challenge_id"] = next((v for n, v in ints if n == 3), None)
            event["success"] = bool(next((v for n, v in ints if n == 2), 0))
        elif typ == "kjp":
            # ContextCreationEvent: ROLE_PLAY=0, FIGHT=1.
            event["kind"] = "context_creation"
            event["context"] = next((v for n, v in ints if n == 1), 0)
            if event["context"] in (0, 1):
                current_turn = None
        elif typ == "kjl":
            # EntitiesDispositionEvent: authoritative positions after a
            # teleport, push/pull, or state re-sync.
            event["kind"] = "fighter_dispositions"
            event["dispositions"] = []
            for n, w, blob in fs:
                # Current Dofus 3 obfuscated envelope uses outer=2 and
                # entity/cell/direction=2/3/4. Keep 1/2/3 as a compatibility
                # fallback for old recorded captures.
                if n not in (1, 2) or w != 2:
                    continue
                fields = _fields(blob)
                if n == 2:  # current build
                    actor = next((_signed(v) for x, ww, v in fields if x == 2 and ww == 0), None)
                    cell = next((v for x, ww, v in fields if x == 3 and ww == 0 and 0 <= v <= 559), None)
                    direction = next((_signed(v) for x, ww, v in fields if x == 4 and ww == 0), None)
                else:  # prior retained captures
                    actor = next((_signed(v) for x, ww, v in fields if x == 1 and ww == 0), None)
                    cell = next((v for x, ww, v in fields if x == 2 and ww == 0 and 0 <= v <= 559), None)
                    direction = next((_signed(v) for x, ww, v in fields if x == 3 and ww == 0), None)
                if actor is not None and cell is not None:
                    update: dict[str, Any] = {"actor_id": int(actor), "cell": int(cell)}
                    if direction is not None:
                        update["direction"] = int(direction)
                    event["dispositions"].append(update)
        elif typ in {"kjz", "kjq"}:
            event["kind"] = "fighter_remove"
            event["actor_ids"] = [int(_signed(v)) for n, w, v in fs if n == 1 and w == 0]
        elif typ == "jnv":
            event["kind"] = "fight_map_information"
            event["map_id"] = next((v for n, v in ints if n == 3), None)
            event["subarea_id"] = next((v for n, v in ints if n == 5), None)
        elif typ == "jvk":
            # FightMapInformationResponse: 1=role-play map, 2=tactical map.
            event["kind"] = "fight_map_information"
            event["map_id"] = next((v for n, v in ints if n == 1), None)
            event["fight_map_id"] = next((v for n, v in ints if n == 2), None)
        elif typ == "jxk":
            # FightPlacementPossiblePositionsEvent. Field 1 wraps two
            # repeated cell lists. The local fighter's confirmed cell
            # identifies which side belongs to the player.
            event["kind"] = "placement_positions"
            event["team"] = next((v for n, v in ints if n == 2), None)
            event["raw_payload_hex"] = value.hex()
            wrapped = next((blob for n, w, blob in fs if n == 1 and w == 2), b"")
            sides: list[list[int]] = [[], []]
            try:
                for n, wire, cells in _fields(wrapped):
                    if n in (1, 2):
                        if wire == 2:
                            sides[n - 1].extend(_packed_varints(cells))
                        elif wire == 0:
                            sides[n - 1].append(int(cells))
            except ValueError:
                sides = [[], []]
            if (all(sides) and all(0 <= cell < 560 for side in sides for cell in side)
                    and not set(sides[0]).intersection(sides[1])):
                event["sides"] = [sorted(set(side)) for side in sides]
        elif typ == "jvj":
            event["kind"] = "turn_marker"
            # AstraBot names this semantic field ``character_id``.  In this
            # obfuscated wire build it is field 3; field 2 is base turn time
            # (typically 300/290).  Keep the build-specific wire number here
            # rather than mistaking the timer for an actor ID.
            actor = next((v for n, v in ints if n == 3), None)
            if actor is not None: event["actor_id"] = actor
            current_turn = (current_turn or 0) + 1
            event["turn"] = current_turn
        elif typ == "jvi":
            event["kind"] = "turn_end"
        elif typ == "jnz":
            # MapMovementEvent: packed path cells, direction, character id.
            event["kind"] = "movement"
            path_blob = next((v for n, w, v in fs if n == 1 and w == 2), b"")
            path = [c for c in _packed_varints(path_blob) if 0 <= c <= 559]
            if path:
                event["path_cells"] = path
                event["start_cell"] = path[0]
                event["end_cell"] = path[-1]
                event["cell"] = path[-1]
            for n, v in ints:
                if n == 4: event["actor_id"] = v
        elif typ == "juh":
            buff = _fight_buff(value)
            event["kind"] = "buff_added" if buff is not None else "fight_update"
            if buff is not None:
                event["buff"] = buff
        elif typ == "juu":
            fields = dict(ints)
            event.update(kind="buff_removed", buff_id=fields.get(1), target_id=fields.get(2))
        elif typ == "jup":
            event["kind"] = "turn_end"
            # Current FightTurnEnd carries action_id first (usually 300) and
            # character_id second.  Treating 300 as a fighter left the state
            # machine temporarily assigned to a non-existent actor.
            actor = next((v for n, v in ints if n == 2), None)
            if actor is not None:
                event["actor_id"] = actor
        elif typ == "jxm":
            event["kind"] = "fight_option"
        elif typ == "jww":
            event["kind"] = "placement_update"
            for n, v in ints:
                if n == 3 and 0 <= v <= 559: event["cell"] = v
                elif n == 2: event["actor_id"] = v
        elif typ == "jxi":
            event["kind"] = "fighter_update"
            for n, v in ints:
                if n == 7 and 0 <= v <= 559: event["cell"] = v
                elif n == 1: event["actor_id"] = v
        elif typ == "jsy":
            # SequenceEndEvent is Astra's action completion barrier. Current
            # wire fields are action=2, sequence type=3, author=4.
            event["kind"] = "sequence_end"
            event["action_id"] = next((v for n, v in ints if n == 2), None)
            event["sequence_type"] = next((v for n, v in ints if n == 3), None)
            event["author_id"] = next((v for n, v in ints if n == 4), None)
        elif typ == "jpn":
            event["kind"] = "obstacle_update"
            event["obstacles"] = [obstacle for n, w, blob in fs if n == 2 and w == 2
                                  if (obstacle := _map_obstacle(blob)) is not None]
        elif typ == "juo":
            event["kind"] = "fighter_synchronize"
            event["fighters"] = [fighter for n, w, blob in fs if n == 1 and w == 2
                                 if (fighter := _fighter_position(blob)) is not None]
        elif typ == "jtk":  # FightRefreshCharacterStatsEvent
            event["kind"] = "fighter_stats_update"
            event["actor_id"] = next((_signed(v) for n, w, v in fs if n == 2 and w == 0), None)
            stats_blob = next((v for n, w, v in fs if n == 1 and w == 2), b"")
            characteristics = {}
            for n, w, record in _fields(stats_blob):
                if n == 4 and w == 2:
                    stat_id, total = _characteristic_total(record)
                    if stat_id in COMBAT_CHARACTERISTICS and total is not None:
                        characteristics[COMBAT_CHARACTERISTICS[stat_id]] = total
                    if stat_id == SHIELD_CHARACTERISTIC and total is not None:
                        event["shield_points"] = max(0, total)
                    if stat_id in (1, 23):
                        _, current = _usable_points(record)
                        if total is not None:
                            event["pa" if stat_id == 1 else "pm"] = total
                        if current is not None:
                            event["pa_current" if stat_id == 1 else "pm_current"] = current
            event["characteristics"] = characteristics
        elif typ == "jwi":
            event["kind"] = "fighter_refresh"
            info = next((blob for n, w, blob in fs if n == 1 and w == 2), b"")
            if (fighter := _fighter_position(info)) is not None:
                event["fighter"] = fighter
        elif typ == "jsq":
            event["kind"] = "action_effect"
            # Keep the original damage/push effect evidence, including fields
            # we cannot yet attribute to collision damage with confidence.
            event["raw_payload_hex"] = value.hex()
            for n, v in ints:
                if n == 22: event["action_id"] = v
                elif n == 36: event["source_id"] = v
            # Effect payloads are nested protobuf messages. Preserve the
            # useful, non-ambiguous coordinates/actor ids without pretending
            # every numeric field is already a decoded HP value.
            nested = [(v) for n, w, v in fs if n in (9, 13, 37) and w == 2]
            target_cells: list[int] = []
            target_ids: list[int] = []
            effect_codes: list[int] = []
            for blob in nested:
                stack = [blob]
                while stack:
                    cur = stack.pop()
                    for n, w, v in _fields(cur):
                        if w == 2:
                            stack.append(v)
                        elif w == 0:
                            sv = _signed(v)
                            if n == 4 and 0 <= sv <= 559: target_cells.append(sv)
                            elif n == 6 and abs(sv) > 559: target_ids.append(sv)
                            elif n in (3, 9, 22) and 1 <= sv <= 10000: effect_codes.append(sv)
            if target_cells: event["target_cells"] = sorted(set(target_cells))
            if target_ids: event["target_ids"] = sorted(set(target_ids))
            if effect_codes: event["effect_codes"] = sorted(set(effect_codes))
            # AstraBot's current Dofus 3 mapping confirms these oneof field
            # numbers for the combat event envelope (GameActionFightEvent).
            if event.get("action_id") == 181 and any(n == 12 and w == 2 for n, w, _ in fs):
                body = next(v for n, w, v in fs if n == 12 and w == 2)
                summoned = _summoned_fighter(body)
                if summoned is not None:
                    event["kind"] = "fighter_summoned"
                    event["fighter"] = summoned
            elif 2 in {n for n, w, _ in fs}:
                event["kind"] = "spell_cast"
                body = next(v for n, w, v in fs if n == 2 and w == 2)
                bf = _fields(body)
                spell_body = next((v for n, w, v in bf if n == 2 and w == 2), b"")
                spell = next((v for n, w, v in _fields(spell_body) if n == 2 and w == 0), None)
                if spell is not None: event["spell_id"] = spell
                for n, v in [(n, _signed(v)) for n, w, v in bf if w == 0]:
                    if n == 5: event["destination_cell"] = v
                    elif n == 6: event["target_id"] = v
            elif 13 in {n for n, w, _ in fs}:
                body = next(v for n, w, v in fs if n == 13 and w == 2)
                vals = {n: _signed(v) for n, w, v in _fields(body) if w == 0}
                event["kind"] = "points_change"; event["delta"] = vals.get(2); event["target_id"] = vals.get(3)
            elif 37 in {n for n, w, _ in fs}:
                body = next(v for n, w, v in fs if n == 37 and w == 2)
                vals = {n: _signed(v) for n, w, v in _fields(body) if w == 0}
                event["kind"] = "hp_loss"; event["hp_loss"] = vals.get(6); event["target_id"] = vals.get(5)
                event["shield_loss"] = vals.get(2, 0)
            elif 39 in {n for n, w, _ in fs}:
                # LifePointsGain: target=2, amount=4. In the 2026-11-28
                # fight, Tigrimas healed themselves between our attacks.
                body = next(v for n, w, v in fs if n == 39 and w == 2)
                vals = {n: _signed(v) for n, w, v in _fields(body) if w == 0}
                event["kind"] = "hp_gain"; event["hp_gain"] = vals.get(4); event["target_id"] = vals.get(2)
            elif 3 in {n for n, w, _ in fs}:
                body = next(v for n, w, v in fs if n == 3 and w == 2)
                event["kind"] = "death"; event["dead_id"] = next((_signed(v) for n, w, v in _fields(body) if n == 2 and w == 0), None)
            elif event.get("action_id") == 4 and any(n == 20 and w == 2 for n, w, _ in fs):
                # Teleport effect (e.g. Pas Chassé). It has no walk packet.
                body = next(v for n, w, v in fs if n == 20 and w == 2)
                vals = {n: _signed(v) for n, w, v in _fields(body) if w == 0}
                destination, target = vals.get(1, 0), vals.get(2)
                if target is not None and 0 <= destination < 560:
                    event.update(kind="teleport", target_id=target, end_cell=destination)
            elif event.get("action_id") == 8 and any(n == 4 and w == 2 for n, w, _ in fs):
                body = next(v for n, w, v in fs if n == 4 and w == 2)
                vals = {n: _signed(v) for n, w, v in _fields(body) if w == 0}
                source, target = event.get("source_id"), vals.get(1)
                old_cell, new_cell = vals.get(2), vals.get(3)
                # Exchange positions: the body gives the target's old and
                # new cells. The source moves to the target's old cell.
                if (source is not None and target is not None and source != target
                        and old_cell in range(560) and new_cell in range(560) and old_cell != new_cell):
                    event["kind"] = "fighter_dispositions"
                    event["dispositions"] = [
                        {"actor_id": target, "cell": new_cell},
                        {"actor_id": source, "cell": old_cell},
                    ]
            elif 5 in {n for n, w, _ in fs}:
                body = next(v for n, w, v in fs if n == 5 and w == 2)
                vals = {n: _signed(v) for n, w, v in _fields(body) if w == 0}
                # Verified against the following movement packet in the
                # 2026-11-25 capture: field 2 is the old cell, 3 the new.
                event["kind"] = "slide"; event["target_id"] = vals.get(1); event["start_cell"] = vals.get(2); event["end_cell"] = vals.get(3)
        elif typ == "jwj":
            event["kind"] = "fighter_show"
            fighter = next((v for n, w, v in fs if n == 1 and w == 2), b"")
            decoded = _fighter_position(fighter)
            if decoded is not None:
                event["fighter"] = decoded
            ff = _fields(fighter)
            actor = next((_signed(v) for n, w, v in ff if n == 1 and w == 0), None)
            disposition = next((v for n, w, v in ff if n == 2 and w == 2), b"")
            df = _fields(disposition)
            cell = next((v for n, w, v in df if n == 3 and w == 0 and 0 <= v <= 559), None)
            if actor is not None: event["actor_id"] = actor
            if cell is not None: event["cell"] = cell
            if decoded is not None and decoded.get("team") is not None: event["team"] = decoded["team"]
            # FightFighterInformation is nested inside ActorInformation.  The
            # wire fields are the obfuscated protobuf numbers used by Dofus 3:
            # stats=7, named_fighter=5, ai_fighter=6, spawn_information=8.
            fighter_info = next((v for n, w, v in _fields(next(
                (v for n, w, v in ff if n == 3 and w == 2), b""))
                if n == 4 and w == 2), b"")
            fif = _fields(fighter_info)
            stats_blob = next((v for n, w, v in fif if n == 7 and w == 2), b"")
            stats: dict[int, int] = {}
            for n, w, blob in _fields(stats_blob):
                if n != 4 or w != 2:
                    continue
                cf = _fields(blob)
                characteristic_id = next((_signed(v) for n, w, v in cf if n == 2 and w == 0), 0)
                # CharacteristicValue, Detailed and DetailedUsable all expose
                # their numeric values through nested varints.  Sum the usable
                # components exactly as AstraBot does; for life points the
                # default (id 0) is the max/base value.
                total = 0
                for n, w, value in cf:
                    if n == 3 and w == 2:  # value.total
                        total += next((_signed(v) for _, ww, v in _fields(value) if ww == 0), 0)
                    elif n in (1, 5) and w == 2:  # usable/detailed
                        total += sum(_signed(v) for _, ww, v in _fields(value) if ww == 0)
                stats[characteristic_id] = total
            if stats:
                event["characteristics"] = {name: stats[key] for key, name in COMBAT_CHARACTERISTICS.items() if key in stats}
                max_hp = stats.get(0)
                vitality = stats.get(11, 0)
                current_delta = stats.get(97, 0)
                if max_hp is not None:
                    event["hp_max"] = max_hp + vitality
                    event["hp"] = max(0, event["hp_max"] + current_delta)
                if 1 in stats: event["pa"] = stats[1]
                if 23 in stats: event["pm"] = stats[23]
            named = next((v for n, w, v in fif if n == 5 and w == 2), b"")
            name = next((v.decode("utf-8", "replace") for n, w, v in _fields(named)
                         if n == 4 and w == 2), None)
            if name:
                event["name"] = name
            ai = next((v for n, w, v in fif if n == 6 and w == 2), b"")
            # In the current obfuscated schema the monster oneof is field 3
            # (older captures used field 1); accept both versions.
            monster_info = next((v for n, w, v in _fields(ai) if n in (1, 3) and w == 2), b"")
            mf = _fields(monster_info)
            monster_id = next((_signed(v) for n, w, v in mf if n == 1 and w == 0), None)
            if monster_id is not None:
                monster_id = next((_signed(v) for n, w, v in mf if n == 3 and w == 0), monster_id)
                meta = _MONSTER_CATALOG.get(monster_id, {})
                # AstraBot's obfuscated mapping identifies lci.gbyz (wire 3)
                # as monster_gid; wire 1 is creature_grade and wire 2 is the
                # concrete creature_level.
                event["monster_id"] = monster_id
                event["name"] = meta.get("name", f"Monster {monster_id}")
                event["grade"] = next((_signed(v) for n, w, v in mf if n == 1 and w == 0), None)
                event["level"] = next((_signed(v) for n, w, v in mf if n == 2 and w == 0), None)
        elif typ == "jwp":
            event["kind"] = "fight_result"
            event["rewards"] = _fight_result_rewards(value)
        else:
            event["kind"] = "fight_update"
        if typ != "jvj" and current_turn is not None:
            event["turn"] = current_turn
        events.append(event)
        if typ == "jwp":
            current_turn = None
    return events


def _fight_snapshot(events: list[dict[str, Any]], monsters: list[NetworkMember],
                    players: list[NetworkPlayer], map_id: int | None) -> dict[str, Any]:
    """Build the planner-facing fight JSON from the ordered protocol trace."""
    active = False
    phase = "out_of_fight"
    turn: int | None = None
    # This must live in the compact snapshot, not only in the retained event
    # trace.  The native combat runner is driven from snapshots as a capture
    # grows; relying on replaying the complete trace made it possible to
    # compare a fresh player turn with a stale/absent turn owner.
    actor_id: int | None = None
    fighters: dict[int, dict[str, Any]] = {}
    buffs: dict[int, dict[int, dict[str, Any]]] = {}
    shield_refreshes: set[int] = set()
    actor_turns: dict[int, int] = {}
    stat_basis: dict[int, dict[str, int]] = {}

    def observe_stats(fighter_id: int, item: dict[str, Any]) -> None:
        # A fresh effective stat includes buffs already applied at this point
        # in the trace. Keep the unbuffed base so the worker adds them once.
        base = stat_basis.setdefault(fighter_id, {})
        values = {**(item.get("characteristics") or {}), **{key: item[key] for key in ("pa", "pm") if key in item}}
        for key, value in values.items():
            if type(value) is int:
                base[key] = value - sum(buff.get("stats", {}).get(key, 0) for buff in buffs.get(fighter_id, {}).values())
    dynamic_blocked: set[int] = set()
    fight_map_confirmed = False
    challenge_proposals: list[dict[str, Any]] = []
    challenges: dict[int, dict[str, Any]] = {}
    placement: dict[str, Any] | None = None
    for event in events:
        kind = event.get("kind")
        if kind == "context_creation":
            placement = None
            buffs.clear(); actor_turns.clear(); stat_basis.clear(); shield_refreshes.clear()
            # This is the authoritative context edge, even before the server
            # has sent the individual fighters.
            if event.get("context") == 1:
                active = True; phase = "placement"; fight_map_confirmed = False
                fighters.clear(); dynamic_blocked.clear(); actor_id = None; turn = None
                challenge_proposals.clear(); challenges.clear()
            elif event.get("context") == 0:
                active = False; phase = "out_of_fight"; fighters.clear(); dynamic_blocked.clear()
                turn = None; actor_id = None
                fight_map_confirmed = False
                challenge_proposals.clear(); challenges.clear()
        elif kind == "challenge_proposals":
            challenge_proposals = list(event.get("challenges") or ())
        elif kind in {"challenge_added", "challenge_selected", "challenge_list", "challenge_targets"}:
            for challenge in event.get("challenges") or ():
                ident = int(challenge["id"])
                previous = challenges.get(ident, {})
                if kind != "challenge_targets" and previous.get("targets") and not challenge.get("targets"):
                    challenge = {**challenge, "targets": previous["targets"]}
                challenges[ident] = {**previous, **challenge}
        elif kind == "challenge_result" and event.get("challenge_id") is not None:
            ident = int(event["challenge_id"])
            challenges[ident] = {**challenges.get(ident, {"id": ident}), "success": bool(event.get("success"))}
        elif kind == "fight_map_information":
            if event.get("map_id") is not None or event.get("fight_map_id") is not None:
                fight_map_confirmed = True
        elif kind == "placement_positions":
            placement = {"sides": event["sides"], "offset": event["offset"]} if event.get("sides") else None
        elif kind == "fighter_synchronize":
            # Astra treats synchronization as the authoritative fighter set,
            # not a visual hint.  Replace old actors, then retain rich fields
            # (name/HP/team) when the refresh did not include them.
            incoming = {int(item["id"]): item for item in event.get("fighters", ())
                        if item.get("id") is not None}
            if incoming:
                old = fighters
                fighters = {}
                for fighter_id, item in incoming.items():
                    fighters[fighter_id] = {**old.get(fighter_id, {}), **item, "id": fighter_id, "alive": True}
                    observe_stats(fighter_id, item)
        elif kind == "fighter_refresh":
            item = event.get("fighter") or {}
            if item.get("id") is not None:
                fighter_id = int(item["id"])
                fighters[fighter_id] = {**fighters.get(fighter_id, {}), **item, "id": fighter_id, "alive": True}
                observe_stats(fighter_id, item)
        elif kind == "fighter_summoned":
            item = event.get("fighter") or {}
            if item.get("id") is not None:
                fighter_id = int(item["id"])
                fighters[fighter_id] = {**fighters.get(fighter_id, {}), **item, "id": fighter_id, "alive": True}
                observe_stats(fighter_id, item)
        elif kind == "buff_added":
            buff = event["buff"]
            recipient = buff["target_id"]
            active_buffs = buffs.setdefault(recipient, {})
            if (state := buff.get("removed_state")) is not None:
                for ident, active_buff in list(active_buffs.items()):
                    if active_buff.get("state") == state:
                        active_buffs.pop(ident)
            else:
                applied = {**buff, "applied_turn": actor_turns.get(recipient, 0), "turn": turn}
                if "shield_percent" in buff:
                    source = fighters.get(buff.get("source"), {})
                    base = source.get("level" if buff["effect_id"] == 1020 else "hp_max")
                    if base is not None:
                        applied["shield"] = base * buff["shield_percent"] // 100
                active_buffs[buff["id"]] = applied
        elif kind == "buff_removed":
            buffs.get(event.get("target_id"), {}).pop(event.get("buff_id"), None)
        elif kind == "fighter_stats_update" and event.get("actor_id") is not None:
            fighter_id = int(event["actor_id"])
            if event.get("shield_points") is not None:
                fighters.setdefault(fighter_id, {"id": fighter_id, "alive": True})["shield_points"] = event["shield_points"]
                shield_refreshes.add(fighter_id)
            if fighter_id in fighters:
                fighter = fighters[fighter_id]
                fighter["characteristics"] = {**fighter.get("characteristics", {}), **event.get("characteristics", {})}
                observe_stats(fighter_id, event)
                for key in ("pa", "pm", "pa_current", "pm_current"):
                    if key in event:
                        fighter[key] = event[key]
        elif kind == "fighter_dispositions":
            # An explicit fight-effect swap identifies both participants
            # even in a recording that began after their roster packets.
            combat_exchange = event.get("type") == "jsq" and event.get("action_id") == 8
            for disposition in event.get("dispositions", ()):
                if disposition.get("actor_id") is None:
                    continue
                fighter_id = int(disposition["actor_id"])
                if fighter_id in fighters or (active and combat_exchange):
                    fighter = fighters.setdefault(fighter_id, {"id": fighter_id, "alive": True})
                    fighter["cell"] = disposition.get("cell", fighter.get("cell"))
        elif kind == "placement_update" and phase == "placement":
            fighter_id, cell = event.get("actor_id"), event.get("cell")
            if fighter_id is not None and cell is not None:
                fighters.setdefault(int(fighter_id), {"id": int(fighter_id), "alive": True})["cell"] = cell
        elif kind == "fighter_remove":
            for removed in event.get("actor_ids", ()):
                fighters.pop(int(removed), None)
                buffs.pop(int(removed), None)
                shield_refreshes.discard(int(removed))
        elif kind == "obstacle_update":
            # MapObstacleUpdateEvent is a replacement list, not a delta.
            dynamic_blocked.clear()
            for obstacle in event.get("obstacles", ()):
                cell = obstacle.get("cell")
                if cell is None:
                    continue
                if obstacle.get("closed"):
                    dynamic_blocked.add(int(cell))
                else:
                    dynamic_blocked.discard(int(cell))
        elif kind == "fighter_show":
            # Fighters can be shown mid-fight (including summons). Their
            # arrival does not return an already-started fight to placement.
            if not active or phase in {"out_of_fight", "ended"}:
                phase = "placement"
            active = True
            if event.get("actor_id") is not None:
                fighter_id = int(event["actor_id"])
                fighter = {**fighters.get(fighter_id, {}), "id": fighter_id, "alive": True}
                for key in ("cell", "team"):
                    if event.get(key) is not None:
                        fighter[key] = event[key]
                # ``fighter`` is the shared normalized decode used by Show,
                # Refresh and Synchronize.  Prefer its explicit values while
                # retaining compatibility with old compact traces.
                fighter.update(event.get("fighter") or {})
                if fighter.get("team") is None and (owner := fighters.get(fighter.get("summoner_id"))):
                    fighter["team"] = owner.get("team")
                for key in ("name", "monster_id", "grade", "level", "hp", "hp_max", "pa", "pm", "shield_points", "characteristics"):
                    if event.get(key) is not None:
                        fighter[key] = event[key]
                fighters[fighter_id] = fighter
                observe_stats(fighter_id, {**(event.get("fighter") or {}), **event})
        elif kind == "turn_marker":
            active = True; phase = "turn"; turn = event.get("turn", turn)
            raw_actor = event.get("actor_id")
            actor_id = int(raw_actor) if raw_actor is not None else None
            if actor_id is not None:
                actor_turns[actor_id] = actor_turns.get(actor_id, 0) + 1
        elif kind == "turn_end":
            phase = "turn_end"
        elif kind == "fight_result":
            active = False; phase = "ended"; fight_map_confirmed = False
        if kind == "movement" and (fighter_id := event.get("actor_id")) in fighters:
            # The same move event also reports overworld players while a
            # fight is active. Only roster events introduce combatants.
            fighters[fighter_id]["cell"] = event.get("end_cell")
        if kind == "hp_loss" and event.get("target_id") is not None:
            fighter_id = int(event["target_id"])
            fighter = fighters.setdefault(fighter_id, {"id": fighter_id, "alive": True})
            if fighter.get("hp") is not None and event.get("hp_loss") is not None:
                remaining = int(fighter["hp"]) - int(event["hp_loss"])
                # Damage alone cannot prove death: the starting HP may be
                # stale, or intervening healing/shields may be unavailable
                # in this capture. A live fighter at estimated zero HP was
                # filtered out by the combat solver even as it attacked us.
                # Preserve uncertainty until a fighter refresh or death event.
                fighter["hp"] = remaining if remaining > 0 else None
            absorbed = event.get("shield_loss") or 0
            if absorbed > 0 and fighter_id not in shield_refreshes:
                # The live characteristic refresh precedes the damage event
                # and already includes this loss. Replay deltas only when
                # that stream has not exposed the shield characteristic.
                if "shield_points" in fighter:
                    fighter["shield_points"] = max(0, fighter["shield_points"] - absorbed)
                for buff in buffs.get(fighter_id, {}).values():
                    used = min(absorbed, buff.get("shield", 0))
                    if used:
                        buff["shield"] -= used
                    absorbed -= used
                    if not absorbed:
                        break
        if kind == "hp_gain" and event.get("target_id") is not None and event.get("hp_gain") is not None:
            fighter_id = int(event["target_id"])
            fighter = fighters.get(fighter_id)
            if fighter is not None and fighter.get("hp") is not None:
                healed = int(fighter["hp"]) + max(0, int(event["hp_gain"]))
                fighter["hp"] = min(healed, int(fighter["hp_max"])) if fighter.get("hp_max") is not None else healed
        if kind in {"slide", "teleport"} and event.get("target_id") is not None and event.get("end_cell") is not None:
            fighter_id = int(event["target_id"])
            fighter = fighters.get(fighter_id)
            if fighter is not None:
                fighter["cell"] = int(event["end_cell"])
        if event.get("dead_id") is not None:
            # A death is an actor lifecycle change, not only an HP display
            # update.  Keep the record for replay/UI but make it non-blocking.
            fighters.setdefault(int(event["dead_id"]), {"id": int(event["dead_id"])})["alive"] = False
    if not active and phase == "ended":
        phase = "out_of_fight"
    # When FighterShow is absent, retain decoded fighter records as evidence,
    # but do not pretend their actor IDs are known.
    if not fighters:
        fighters = {-(i + 1): {"id": -(i + 1), "kind": "monster", "cell": m.cell,
                              "monster_id": m.monster_id, "name": m.name,
                              "grade": m.grade, "level": m.level, "alive": True}
                    for i, m in enumerate(monsters)}
    if not active:
        fighters = {}
        actor_id = None
    for ident, fighter in fighters.items():
        basis = stat_basis.get(ident, {})
        pending_buffs = list(buffs.get(ident, {}).values())
        if ident not in shield_refreshes and any("shield" in buff for buff in pending_buffs):
            fighter["shield_points"] = max(fighter.get("shield_points", 0),
                                            sum(buff.get("shield", 0) for buff in pending_buffs))
        if pending_buffs:
            fighter["buffs"] = pending_buffs
            fighter["turn_count"] = actor_turns.get(ident, 0)
        if basis:
            fighter["buff_stat_base"] = basis
        for key in ("pa", "pm"):
            if key in basis:
                fighter[f"{key}_effective"] = max(0, basis[key] + sum(buff.get("stats", {}).get(key, 0) for buff in pending_buffs))
    return {"active": active, "phase": phase, "map_id": map_id, "turn": turn, "actor_id": actor_id,
            "challenge_proposals": challenge_proposals, "challenges": list(challenges.values()),
            "placement": placement if active and phase == "placement" else None,
            "map_confirmed": fight_map_confirmed, "dynamic_blocked": sorted(dynamic_blocked),
            "fighters": list(fighters.values()),
            "events": events if active else [],
            "monster_records": [{"monster_id": m.monster_id, "name": m.name,
                                 "grade": m.grade, "level": m.level, "cell": m.cell} for m in monsters],
            "player_records": [{"entity_id": p.entity_id, "name": p.name, "cell": p.cell} for p in players]}


def _dialog(stream: bytes) -> NetworkDialog | None:
    """Reduce AstraBot's NPC-dialog lifecycle aliases (ilx/ilf/kis)."""
    active: NetworkDialog | None = None
    actor_id: int | None = None
    for _, typ, value in _any_events(stream):
        fields = _fields(value)
        if typ == "ilx":  # NpcDialogCreationEvent; current build field 5 = actor id
            actor_id = next((_signed(v) for n, w, v in fields if n == 5 and w == 0), actor_id)
        elif typ == "ilf":  # NpcDialogQuestionEvent
            message_id = next((v for n, w, v in fields if n == 3 and w == 0), None)
            replies: list[int] = []
            replies_decoded = message_id is not None
            for n, w, blob in fields:
                if n != 1:
                    continue
                reply_id = next((v for a, b, v in _fields(blob) if a == 1 and b == 0), None) if w == 2 else None
                if reply_id is not None:
                    replies.append(int(reply_id))
                else:
                    replies_decoded = False
            params = [value.decode("utf-8", "replace") for n, w, value in fields if n == 2 and w == 2]
            stage = {"message_id": int(message_id) if message_id is not None else None,
                     "params": params, "replies": replies, "replies_decoded": replies_decoded}
            if active is not None and active.actor_id == actor_id:
                active.message_id, active.params, active.replies = stage["message_id"], params, replies
                active.stages.append(stage)
            else:
                active = NetworkDialog(actor_id, stage["message_id"], params, replies, [stage])
        elif typ == "kis":  # DialogLeaveEvent
            active = None
    return active


def _spells(stream: bytes, character_id: int | None = None) -> list[dict[str, Any]]:
    """Reduce learned spells and the current character's fight synchronization."""
    spells: list[dict[str, Any]] = []
    for _, typ, value in _any_events(stream):
        if typ not in {"hkh", "juf"}:
            continue
        event_fields = _fields(value)
        if typ == "juf":
            owner = next((int(v) for n, w, v in event_fields if n == 4 and w == 0), None)
            if character_id is None or owner != character_id:
                continue
        current: list[dict[str, Any]] = []
        for number, wire, blob in event_fields:
            if number != (1 if typ == "hkh" else 5) or wire != 2:
                continue
            fields = _fields(blob)
            spell_id = next((v for n, w, v in fields if n == 2 and w == 0), None)
            if spell_id is None:
                continue
            current.append({
                "spell_id": int(spell_id),
                "level": next((v for n, w, v in fields if n == 1 and w == 0), None),
                "available": next((bool(v) for n, w, v in fields if n == 4 and w == 0), True),
            })
        if current:
            spells = current
    return spells


def _join_character_actor(character: NetworkCharacter, players: list[NetworkPlayer],
                          fight_players: list[NetworkPlayer]) -> None:
    """Enrich the character record from the current role-play/fight actor list."""
    if character.entity_id is None:
        return
    own = next((p for p in players if p.entity_id == character.entity_id), None)
    if own is None:
        # During a fight the role-play player list is intentionally cleared in
        # favour of combat fighters, but the identity is the same entity.
        own = next((p for p in fight_players if p.entity_id == character.entity_id), None)
    if own is not None:
        character.cell = own.cell
        character.name = own.name or character.name


def _shortcuts(stream: bytes) -> list[dict[str, Any]]:
    """Reduce AstraBot's ShortcutBarContentEvent (ism) and refreshes (ite)."""
    bars: dict[int, dict[int, dict[str, Any]]] = {}
    for _, typ, value in _any_events(stream):
        if typ not in {"ism", "ite"}:
            continue
        fields = _fields(value)
        # Full bar content and individual refresh packets use opposite field
        # numbers. Treating a refresh like content silently dropped every edit.
        bar_field, entry_field = (2, 1) if typ == "ism" else (1, 2)
        bar = next((int(v) for n, w, v in fields if n == bar_field and w == 0), 0)
        entries = [blob for n, w, blob in fields if n == entry_field and w == 2]
        if typ == "ism":
            bars[bar] = {}
        target = bars.setdefault(bar, {})
        for blob in entries:
            sf = _fields(blob)
            slot = next((int(v) for n, w, v in sf if n == 3 and w == 0), None)
            if slot is None:
                continue
            record: dict[str, Any] = {"bar": bar, "slot": slot, "kind": "unknown"}
            for number, wire, payload in sf:
                if wire != 2:
                    continue
                inner = _fields(payload)
                value_id = next((int(v) for _, w, v in inner if w == 0), None)
                if number == 2:
                    # Both shortcut variants share the obfuscated envelope.
                    # Item shortcuts expose a second scalar gid; a single
                    # nested ID is a spell shortcut in the current client.
                    gid = next((int(v) for n, w, v in inner if n == 2 and w == 0), None)
                    if gid is None:
                        record.update(kind="spell", spell_id=value_id)
                    else:
                        record.update(kind="item", uid=value_id, gid=gid)
            target[slot] = record
    return [entry for bar in sorted(bars) for _, entry in sorted(bars[bar].items())]


def _market_state(stream: bytes, client_stream: bytes = b"") -> dict[str, Any]:
    """Read Astra's current seller-start and per-item price event mappings.

    An observation is not proof the exchange is still open; callers must use
    a fresh session and verify the screen before taking any action.
    """
    result: dict[str, Any] = {"observed": False, "open": False, "house_open": False, "mode": None, "slots_max": None, "allowed_types": [], "listings": [], "prices": {}, "price_history": {}, "arbitrage_quotes": {}}
    for offset, typ, blob in _any_events(stream, complete_only=True):
        fields = _fields(blob)
        if typ == "kao":  # ExchangeBidSellerStartedEvent
            conditions = next((v for n, w, v in fields if n == 1 and w == 2), b"")
            maximum = next((int(v) for n, w, v in _fields(conditions) if n == 2 and w == 0), None)
            lot_sizes = []
            tax = None
            for n, w, value in _fields(conditions):
                if n == 7 and w == 0:
                    lot_sizes.append(value)
                elif n == 7 and w == 2:
                    try:
                        lot_sizes.extend(_packed_varints(value))
                    except ValueError:
                        lot_sizes = []
                elif n == 5 and w == 5:
                    tax = struct.unpack("<f", value)[0]
            allowed_types = []
            for n, w, value in _fields(conditions):
                if n == 1 and w == 0:
                    allowed_types.append(int(value))
                elif n == 1 and w == 2:
                    try:
                        allowed_types.extend(_packed_varints(value))
                    except ValueError:
                        allowed_types = []
            listings = []
            for n, w, listing in fields:
                if n != 3 or w != 2:
                    continue
                parts = _fields(listing)
                item = next((v for a, b, v in parts if a == 3 and b == 2), b"")
                data = {a: int(v) for a, b, v in _fields(item) if b == 0}
                listings.append({"gid": data.get(1), "uid": data.get(3), "quantity": data.get(4),
                                 "price": next((int(v) for a, b, v in parts if a == 4 and b == 0), None)})
            result.update(observed=True, open=True, house_open=True, mode="sell", session_offset=offset, slots_max=maximum, allowed_types=allowed_types, listings=listings, prices={}, selected_gid=None,
                          lot_sizes=lot_sizes or [1, 10, 100, 1000], tax_percentage=tax)
        elif typ == "jyt":  # ExchangeBidBuyerStartedEvent
            result.update(open=False, house_open=True, mode="buy", selected_gid=None)
        elif typ == "kbr":  # ExchangeLeaveEvent
            result["open"] = False
            result["house_open"] = False
            result["mode"] = None
            result["selected_gid"] = None
        elif typ == "jyy" and result["open"]:  # ExchangeBidPriceEvent
            gid = next((int(v) for n, w, v in fields if n == 2 and w == 0), None)
            seller = next((v for n, w, v in fields if n == 1 and w == 2), None)
            if gid is None or seller is None:
                continue
            prices: list[int] = []
            for n, w, value in _fields(seller):
                if n == 2 and w == 0:
                    prices.append(int(value))
                elif n == 2 and w == 2:
                    try:
                        prices.extend(_packed_varints(value))
                    except ValueError:
                        prices = []
            result["prices"][str(gid)] = {"minimum_prices": prices,
                "average_price": next((int(v) for n, w, v in fields if n == 3 and w == 0), None), "offset": offset}
            result["arbitrage_quotes"][str(gid)] = {"minimum_prices": prices, "lot_sizes": result["lot_sizes"],
                                                       "tax_percentage": result["tax_percentage"]}
            result["selected_gid"] = gid
        elif typ == "ire":  # ObjectAveragePricesHistoryEvent (Cours du marché)
            history = {1: 0, 3: 0}
            gids = set()
            for n, w, value in fields:
                if n not in (1, 3) or w != 2:
                    continue
                row = {field: raw for field, wire, raw in _fields(value)
                       if (field, wire) in {(2, 0), (3, 2), (4, 0)}}
                if not row.get(2) or not re.fullmatch(rb"\d{4}-\d\d-\d\dT[^\x00-\x20]+", row.get(3, b"")):
                    continue
                gids.add(row[2])
                history[n] += row.get(4, 0)
            if len(gids) == 1:
                result["price_history"][str(gids.pop())] = {"last_24h": history[1], "last_month": history[3]}
        elif typ == "jxt" and result["observed"]:  # ExchangeBidHouseItemAddedEvent
            item = next((v for n, w, v in fields if n == 2 and w == 2), b"")
            data = {n: int(v) for n, w, v in _fields(item) if w == 0}
            if data.get(3) is not None:
                result["listings"] = [x for x in result["listings"] if x.get("uid") != data[3]]
                result["listings"].append({"gid": data.get(1), "uid": data[3], "quantity": data.get(4),
                    # Runtime sale observed: field 1 was the exact entered
                    # price (3437); field 3 was the 28-day duration in seconds.
                    "price": next((int(v) for n, w, v in fields if n == 1 and w == 0), None)})
        elif typ == "jye" and result["observed"]:  # ExchangeBidHouseItemRemovedEvent
            uid = next((int(v) for n, w, v in fields if n == 1 and w == 0), None)
            if uid is not None:
                result["listings"] = [x for x in result["listings"] if x.get("uid") != uid]
    # The client sends one ExchangeBidHousePriceRequest per selected item.
    # Keep the ordered IDs, so a burst of icon clicks can be reconciled after
    # all clicks have been sent without waiting between individual inputs.
    result["price_requests"] = [
        {"offset": offset, "gid": int(gid)}
        for offset, typ, blob in _any_events(client_stream) if typ == "kap"
        for gid in [next((v for n, w, v in _fields(blob) if n == 1 and w == 0), None)]
        if gid is not None
    ]
    # Price responses can arrive after a later selection. The most recent
    # client price request reflects the current selection more accurately than
    # the last server response, but only for an item quoted in this session.
    if result["open"] and result["price_requests"]:
        requested = result["price_requests"][-1]["gid"]
        if str(requested) in result["prices"]:
            result["selected_gid"] = requested
    return result


def _self_server_id(stream: bytes, character_id: int | None) -> int | None:
    """Use a self WhoIsEvent only when it identifies the current character.

    Current Astra mapping: lns fields 3=self, 6=server ID, 12=character ID.
    Other players' whois results and incomplete/old events are not evidence.
    """
    if character_id is None:
        return None
    found = None
    for _, typ, payload in _any_events(stream):
        if typ != "lns":
            continue
        values = {n: _signed(value) for n, wire, value in _fields(payload) if wire == 0}
        if values.get(3) == 1 and values.get(12) == character_id and values.get(6, 0) > 0:
            found = int(values[6])
    return found


class LiveFlowDecoder:
    """Keep 3.8 reducer state for one TCP flow and decode only new envelopes."""

    def __init__(self) -> None:
        self._stream = b""
        self._last_offset = -1
        self._state = None

    def decode(self, stream: bytes, client_stream: bytes, packets: int) -> NetworkScan:
        from .network_scan_38 import CurrentBuildState, is_current_build, parse_current_build

        if self._state is not None and not stream.startswith(self._stream):
            # A capture reset or TCP reassembly can insert earlier bytes.
            self._state = None
            self._last_offset = -1
        events = _any_events(stream, complete_only=True, after_offset=self._last_offset)
        if self._state is None:
            if not is_current_build(events):
                return parse_streams(stream, client_stream, packets)
            self._state = CurrentBuildState()
        scan = parse_current_build(events, len(stream), packets, state=self._state)
        if events:
            self._last_offset = events[-1][0]
        self._stream = stream

        # Published observations are enriched by the dashboard and may
        # outlive the next poll. Detach mutable state while sharing individual
        # records in the append-only protocol and event histories.
        snapshot = copy(scan)
        for name in ("character", "inventory", "quests", "dialog", "storage", "interactives",
                     "stated_elements", "spells", "shortcuts", "fight_loadouts", "fight_terrain"):
            setattr(snapshot, name, deepcopy(getattr(scan, name)))
        for name in ("protocol_events", "fight_events", "map_events"):
            setattr(snapshot, name, list(getattr(scan, name)))
        snapshot.fight_cast_requests = _fight_cast_requests(client_stream, current_build=True)
        snapshot.movement_request_offset = _movement_request_offset_38(client_stream)
        return snapshot


def parse_streams(stream: bytes, client_stream: bytes = b"", packets: int = 0) -> NetworkScan:
    """Decode already reassembled server/client streams.

    The passive pcap reader and each managed local proxy bridge use the exact
    same reducer.  Keeping this boundary byte-stream based means account
    routing never needs to fake PCAP headers or merge separate clients.
    """
    from .network_scan_38 import is_current_build, parse_current_build

    events = _any_events(stream, complete_only=True)
    if is_current_build(events):
        scan = parse_current_build(events, len(stream), packets)
        scan.fight_cast_requests = _fight_cast_requests(client_stream, current_build=True)
        scan.movement_request_offset = _movement_request_offset_38(client_stream)
        return scan
    map_id, map_events, interactives, stated_elements = _map_events(stream)
    groups: list[NetworkGroup] = []
    players: list[NetworkPlayer] = []
    for value in _any_values(stream, b"jnj"):
        for number, wire, actor in _fields(value):
            if number != 3 or wire != 2:
                continue
            actor_fields = _fields(actor)
            ids = [v for n, w, v in actor_fields if n == 1 and w == 0]
            position = next((v for n, w, v in actor_fields if n == 2 and w == 2), b"")
            cells = [v for n, w, v in _fields(position) if n == 3 and w == 0]
            if not ids:
                continue
            entity_id = _signed(ids[0])
            cell = cells[0] if cells else None
            kind, role_payload = _actor_role(actor)
            if kind == "monster_group" and role_payload is not None:
                groups.append(NetworkGroup(entity_id, cell, _monster_members(role_payload)))
            elif kind == "player":
                record = _actor_record(actor)
                players.append(NetworkPlayer(entity_id, record.get("name") if record else None, cell))
    # jnj is emitted for every map visited during a capture.  Keeping every
    # decoded record makes mobs from earlier maps appear to accumulate in the
    # dashboard.  The last map snapshot is the authoritative current map;
    # retain only actors present there and apply any subsequent movement events
    # to their displayed cells.
    snapshots = [e for e in map_events if e.get("kind") == "map_snapshot"]
    if snapshots:
        latest = max(snapshots, key=lambda e: int(e.get("offset", 0)))
        latest_offset = int(latest.get("offset", 0))
        interactives = [item for item in interactives if int(item.get("_offset", -1)) >= latest_offset]
        stated_elements = [item for item in stated_elements if int(item.get("_offset", -1)) >= latest_offset]
        for item in interactives:
            item.pop("_offset", None)
        for item in stated_elements:
            item.pop("_offset", None)
        current: dict[int, dict[str, Any]] = {}
        for actor in latest.get("actors", []):
            actor_id = actor.get("entity_id")
            if actor_id is not None:
                current[int(actor_id)] = dict(actor)
        # Subsequent actor-show messages add or refresh current-map actors;
        # removals remove them until a later show introduces them again.
        for event in map_events:
            if int(event.get("offset", 0)) < latest_offset:
                continue
            if event.get("kind") == "actors_snapshot":
                for actor in event.get("actors", []):
                    actor_id = actor.get("entity_id")
                    if actor_id is not None:
                        actor_id = int(actor_id)
                        previous = current.get(actor_id, {})
                        current[actor_id] = {**previous, **actor,
                                             "metadata": actor.get("metadata") or previous.get("metadata", {})}
            elif event.get("kind") == "movement":
                actor_id = event.get("actor_id")
                if actor_id is not None and int(actor_id) in current:
                    current[int(actor_id)]["cell"] = event.get("end_cell")
            elif event.get("kind") == "element_removed" and event.get("element_id") is not None:
                current.pop(int(event["element_id"]), None)
        # Rebuild from the latest snapshot itself.  Entity IDs are local to a
        # map context and can be reused; filtering an all-session list by ID
        # makes a previous map's monster appear where a current NPC stands.
        groups = []
        players = []
        for actor in current.values():
            actor_id = int(actor["entity_id"])
            if actor.get("kind") == "monster_group":
                raw_members = (actor.get("metadata") or {}).get("members", [])
                members = [NetworkMember(
                    int(member["monster_id"]), member.get("raw_field_4"), member.get("name"),
                    list(member.get("levels") or []), member.get("level_override"),
                    list(member.get("xp_levels") or []),
                ) for member in raw_members]
                groups.append(NetworkGroup(actor_id, actor.get("cell"), members))
            elif actor.get("kind") == "player":
                players.append(NetworkPlayer(actor_id, actor.get("name"), actor.get("cell")))
    fight_monsters = _fight_monsters(stream)
    fight_players = _fight_players(stream)
    fight_events = _fight_events(stream)
    character = _character_stats(stream)
    profession_events = deque(maxlen=256)
    inventory, jobs = _inventory_and_jobs(stream, profession_events=profession_events)
    dialog = _dialog(stream)
    spells = _spells(stream, character.entity_id)
    shortcuts = _shortcuts(stream)
    quests = _quests(stream)
    achievements = _achievements(stream)
    _join_character_actor(character, players, fight_players)
    character.server_id = _self_server_id(stream, character.entity_id)
    protocol_events: list[NetworkProtocolEvent] = []
    for offset, alias, value in _any_events(stream):
        scalars: dict[str, list[int]] = {}
        for number, wire, raw in _fields(value):
            if wire == 0:
                scalars.setdefault(str(number), []).append(_signed(raw))
        protocol_events.append(NetworkProtocolEvent(offset, alias, len(value), scalars))
    return NetworkScan(groups=groups, players=players, packets=packets, bytes=len(stream),
                       fight_monsters=fight_monsters, fight_players=fight_players,
                       placement_moves=_placement_moves(client_stream), fight_map_id=_fight_map_id(stream),
                       fight_events=fight_events, fight_cast_requests=_fight_cast_requests(client_stream),
                       map_id=map_id, map_events=map_events,
                       interactives=interactives, stated_elements=stated_elements,
                       character=character, protocol_events=protocol_events,
                       inventory=inventory, market=_market_state(stream, client_stream), jobs=jobs, dialog=dialog, craft=_craft_state(stream), storage=_storage_state(stream), spells=spells, shortcuts=shortcuts,
                       quests=quests, achievements=achievements, profession_events=list(profession_events))


def parse_capture(path: str | Path) -> NetworkScan:
    """Decode the one passive capture stream (legacy/read-only path)."""
    stream, client_stream, packets = _pcap_streams(Path(path))
    return parse_streams(stream, client_stream, packets)


def scan_json(scan: NetworkScan) -> dict[str, Any]:
    return {
        "protocol_version": scan.protocol_version,
        "packets": scan.packets,
        "bytes": scan.bytes,
        "groups": [{"entity_id": g.entity_id, "cell": g.cell,
                     "members": [{"monster_id": m.monster_id, "name": m.name,
                                   "grade": m.grade, "level": m.level,
                                   "levels": m.levels, "raw_field_4": m.raw_field_4, "xp": m.xp} for m in g.members]}
                    for g in scan.groups],
        "players": [{"entity_id": p.entity_id, "name": p.name, "cell": p.cell} for p in scan.players],
        "fight_monsters": [{"monster_id": m.monster_id, "name": m.name,
                            "grade": m.grade, "level": m.level, "cell": m.cell} for m in scan.fight_monsters],
        "fight_players": [{"entity_id": p.entity_id, "name": p.name, "cell": p.cell} for p in scan.fight_players],
        "fight_events": scan.fight_events,
        "fight_cast_requests": scan.fight_cast_requests,
        "movement_request_offset": scan.movement_request_offset,
        "placement_moves": scan.placement_moves,
        "fight_map_id": scan.fight_map_id,
        "fight_terrain": scan.fight_terrain,
        "fight": _fight_snapshot(scan.fight_events, scan.fight_monsters, scan.fight_players, scan.fight_map_id),
        "map_id": scan.map_id,
        "map_events": scan.map_events,
        "interactives": scan.interactives,
        "stated_elements": scan.stated_elements,
        "character": {
            "level": scan.character.level,
            "name": scan.character.name,
            "experience": scan.character.experience,
            "experience_next": scan.character.experience_next,
            "experience_floor": scan.character.experience_floor,
            "energy_points": scan.character.energy_points,
            "hp": scan.character.hp,
            "hp_max": scan.character.hp_max,
            "pa": scan.character.pa,
            "pm": scan.character.pm,
            "entity_id": scan.character.entity_id,
            "cell": scan.character.cell,
            "server_id": scan.character.server_id,
            "characteristics": scan.character.characteristics,
            "breed_id": scan.character.breed_id,
            "appearance_skins": scan.character.appearance_skins,
        },
        "dialog": None if scan.dialog is None else {
            "actor_id": scan.dialog.actor_id, "message_id": scan.dialog.message_id,
            "params": scan.dialog.params, "replies": scan.dialog.replies, "stages": scan.dialog.stages,
        },
        "craft": scan.craft,
        "storage": scan.storage,
        "market": scan.market,
        "zone_bonuses": scan.zone_bonuses,
        "spells": scan.spells,
        "shortcuts": scan.shortcuts,
        "fight_loadouts": scan.fight_loadouts,
        "quests": scan.quests,
        "achievements": scan.achievements,
        "inventory": {
            "observed": scan.inventory.observed,
            "kamas": scan.inventory.kamas,
            "weight": scan.inventory.weight,
            "weight_max": scan.inventory.weight_max,
            "objects": scan.inventory.objects,
            "seen_gids": scan.inventory.seen_gids,
        },
        "jobs": [{"job_id": j.job_id, "level": j.level, "xp": j.xp,
                  "xp_floor": j.xp_floor, "xp_next": j.xp_next, "update_offset": j.update_offset} for j in scan.jobs],
        "profession_events": scan.profession_events,
        "forgemage_result": scan.forgemage_result,
        # Keep the complete server message inventory visible to the UI/debugger.
        # Decoded reducers consume selected aliases; unknown aliases remain
        # inspectable by size and scalar fields instead of being discarded.
        "protocol_events": [{"offset": e.offset, "alias": e.alias, "size": e.size,
                              "scalar_fields": e.scalar_fields} for e in scan.protocol_events],
    }
