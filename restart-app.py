#!/usr/bin/env python3
"""Restart the supervised backend and one managed Dofus account.

Run with .venv/bin/python restart-app.py [profile-id].  The already-running
run.sh supervisor retains any privileges it was started with.
"""
import argparse
import asyncio
import json
import time
import urllib.error
import urllib.request

import websockets


def request(url, method="GET", timeout=5):
    req = urllib.request.Request(url, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return json.load(response)


async def wait_for(description, predicate, timeout):
    deadline = time.monotonic() + timeout
    last_error = None
    while time.monotonic() < deadline:
        try:
            value = predicate()
            if value:
                return value
        except (OSError, ValueError, urllib.error.URLError) as exc:
            last_error = exc
        await asyncio.sleep(1)
    raise RuntimeError(f"Timed out waiting for {description}" + (f": {last_error}" if last_error else ""))


async def restart(profile, base, frontend, timeout, expected_character=None):
    accounts = request(base + "/api/accounts")
    profile = profile or accounts.get("active_profile_id")
    if not profile:
        raise RuntimeError("No active profile; pass a profile ID explicitly")
    profile_data = next((p for p in accounts.get("profiles", []) if p.get("id") == profile), None)
    if profile_data is None:
        raise RuntimeError(f"Unknown profile: {profile}")
    previous_name = ((profile_data.get("observation") or {}).get("character") or {}).get("name")
    expected_character = expected_character or previous_name
    if not expected_character:
        raise RuntimeError("Character identity is unknown; supply --character before restarting")
    clients = [c for c in accounts.get("clients", []) if c.get("state") in ("launched", "launching")]
    if any(c.get("profile_id") != profile for c in clients):
        raise RuntimeError("Another profile is running; refusing to interrupt it")
    goal = request(base + "/api/agent/goal")
    if goal.get("active"):
        print("Pausing the active goal", flush=True)
        request(base + "/api/agent/goal/pause", "POST")
    if clients:
        # Pausing stops the runner but an already queued attack can still
        # start a fight. Never close the game while input is pending or the
        # live protocol reports combat, including a rejoined fight.
        context = request(base + "/api/agent/context")
        actions = context.get("action_status") or {}
        if not actions.get("idle"):
            raise RuntimeError("Game input is still pending; refusing to close Dofus")
        if context.get("scan_state") != "listening":
            raise RuntimeError("Live game state is unavailable; refusing to close Dofus")
        if ((context.get("context") or {}).get("map") or {}).get("in_fight"):
            raise RuntimeError("A fight is active; refusing to close Dofus")
        print(f"Closing {profile}", flush=True)
        request(base + f"/api/dofus/{profile}/close", "POST", timeout=30)
    print("Restarting the backend", flush=True)
    request(base + "/api/server/restart", "POST")
    # The endpoint replies before shutting down.  Wait for that shutdown
    # before probing, so an old response cannot be mistaken for the new server.
    await asyncio.sleep(2)
    await wait_for("backend restart", lambda: request(base + "/api/accounts"), timeout)
    ws_url = base.replace("http://", "ws://", 1).replace("https://", "wss://", 1) + "/ws"
    print(f"Launching {profile}", flush=True)
    # The initial network snapshot can exceed websockets' 1 MiB default after
    # a long game session. The launch may already have succeeded by the time
    # that oversized initial message arrives, so disconnecting here makes a
    # successful restart look like a failure.
    async with websockets.connect(ws_url, open_timeout=10, max_size=32 * 1024 * 1024) as ws:
        await ws.send(json.dumps({"type": "accounts.profile.open", "id": "restart-app", "payload": {"profile_id": profile}}))
        while True:
            message = json.loads(await asyncio.wait_for(ws.recv(), timeout=15))
            if message.get("id") == "restart-app":
                if not message.get("payload", {}).get("ok"):
                    raise RuntimeError(f"Launch rejected: {message.get('payload')}")
                break

    def connected():
        data = request(base + "/api/accounts")
        client = next((c for c in data.get("clients", []) if c.get("profile_id") == profile), {})
        if client.get("state") == "error":
            raise RuntimeError(f"Game launch failed: {client.get('error')}")
        observation = next((p.get("observation") for p in data.get("profiles", []) if p.get("id") == profile), None) or {}
        context = request(base + "/api/agent/context")
        map_id = observation.get("map_id")
        if (data.get("active_profile_id") == profile and client.get("state") == "launched"
                and context.get("scan_state") == "listening" and map_id is not None
                and (context.get("context", {}).get("map") or {}).get("map_id") == map_id
                and (observation.get("character") or {}).get("name") == expected_character):
            return client, observation
        return None

    client, observation = await wait_for("live character and map", connected, timeout)
    with urllib.request.urlopen(frontend, timeout=5) as response:
        if response.status != 200:
            raise RuntimeError(f"Frontend returned HTTP {response.status}")
    print(f"Connected: {observation['character']['name']}, map {observation['map_id']}; "
          f"PID {client['pid']}. Dashboard is responding. Goal remains paused.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", nargs="?", help="profile ID (defaults to selected profile)")
    parser.add_argument("--backend", default="http://127.0.0.1:8765")
    parser.add_argument("--frontend", default="http://localhost:5173/")
    parser.add_argument("--timeout", type=int, default=120)
    parser.add_argument("--character", help="expected character name if not currently observed")
    args = parser.parse_args()
    try:
        asyncio.run(restart(args.profile, args.backend.rstrip("/"), args.frontend, args.timeout, args.character))
    except (RuntimeError, OSError, ValueError, asyncio.TimeoutError) as exc:
        parser.exit(1, f"Restart failed: {exc}\n")


if __name__ == "__main__":
    main()
