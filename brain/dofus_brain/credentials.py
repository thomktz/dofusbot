"""Local credential storage backed by the logged-in macOS user's Keychain.

Passwords are never written to ``brain/config`` or returned through the web
socket.  A root-run dashboard targets ``SUDO_USER``'s login keychain so the
same saved profiles work with ``sudo ./run.sh``.
"""
from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass


SERVICE = "com.thomaskientz.dofus-agent.ankama"


@dataclass(frozen=True)
class Login:
    email: str
    password: str


class KeychainCredentials:
    def __init__(self, service: str = SERVICE):
        self.service = service

    @staticmethod
    def _account(profile_id: str) -> str:
        return f"profile:{str(profile_id)}"

    @staticmethod
    def _command_prefix() -> list[str]:
        # ``security`` talks to root's keychain when the app is run via sudo;
        # credentials belong to the signed-in player instead.
        if os.geteuid() == 0 and os.environ.get("SUDO_USER"):
            return ["/usr/bin/sudo", "-u", os.environ["SUDO_USER"], "/usr/bin/security"]
        return ["/usr/bin/security"]

    def has(self, profile_id: str) -> bool:
        try:
            self.load(profile_id)
            return True
        except KeyError:
            return False

    def load(self, profile_id: str) -> Login:
        proc = subprocess.run(
            [*self._command_prefix(), "find-generic-password", "-s", self.service,
             "-a", self._account(profile_id), "-w"],
            text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False,
        )
        if proc.returncode:
            raise KeyError(profile_id)
        try:
            data = json.loads(proc.stdout)
            email, password = str(data["email"]).strip(), str(data["password"])
        except (ValueError, KeyError, TypeError) as exc:
            raise KeyError(profile_id) from exc
        if not email or not password:
            raise KeyError(profile_id)
        return Login(email, password)

    def save(self, profile_id: str, email: str, password: str) -> None:
        email, password = str(email).strip(), str(password)
        if not email or not password:
            raise ValueError("email and password are required")
        secret = json.dumps({"email": email, "password": password}, separators=(",", ":"))
        proc = subprocess.run(
            [*self._command_prefix(), "add-generic-password", "-U", "-s", self.service,
             "-a", self._account(profile_id), "-w", secret],
            text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        )
        if proc.returncode:
            raise RuntimeError((proc.stderr or "could not save credentials in macOS Keychain").strip())

    def delete(self, profile_id: str) -> None:
        subprocess.run(
            [*self._command_prefix(), "delete-generic-password", "-s", self.service,
             "-a", self._account(profile_id)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
        )
