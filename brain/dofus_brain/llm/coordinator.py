"""One local-model scheduler shared by independent Dofus accounts."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
import sys
from time import perf_counter
from typing import Any, Callable

from .base import LLMClient, LLMResponse

log = logging.getLogger(__name__)

@dataclass
class PlannerQueueStatus:
    active_account_id: int | None = None
    queued: int = 0
    completed: int = 0
    last_wait_ms: float | None = None

    def to_json(self) -> dict[str, int | float | None]:
        return {"active_account_id": self.active_account_id, "queued": self.queued,
                "completed": self.completed, "last_wait_ms": self.last_wait_ms}


class SharedLLMCoordinator:
    """Serialise account-scoped planner calls through one loaded local model.

    Account state remains independent; only inference capacity is shared. This
    prevents Ollama from loading a 4B model once per account and makes queued
    work observable to the dashboard.
    """

    def __init__(self, llm: LLMClient, on_activity: Callable[[int], None] | None = None):
        self.llm = llm
        self._lock = asyncio.Lock()
        self.status = PlannerQueueStatus()
        self._on_activity = on_activity

    async def chat_json(self, account_id: int, prompt: str, **kwargs: Any) -> LLMResponse:
        queued_at = perf_counter()
        purpose = sys._getframe(1).f_code.co_name
        self.status.queued += 1
        waiting = True
        try:
            async with self._lock:
                self.status.queued -= 1
                waiting = False
                account_id = int(account_id)
                self.status.active_account_id = account_id
                self.status.last_wait_ms = round((perf_counter() - queued_at) * 1000, 1)
                scoped_prompt = (
                    f"Planner account scope: {int(account_id)}. Use only the state supplied for this account. "
                    "Never infer facts or entities from another account.\n\n" + prompt
                )
                try:
                    if self._on_activity is not None:
                        self._on_activity(account_id)
                    inference_at = perf_counter()
                    response = await self.llm.chat_json(scoped_prompt, **kwargs)
                    timings = response.timings
                    log.info("planner timing account=%s purpose=%s wall_ms=%.1f queue_ms=%s "
                             "load_ms=%s prompt_ms=%s eval_ms=%s attempts=%s",
                             account_id, purpose, (perf_counter() - inference_at) * 1000,
                             self.status.last_wait_ms, timings.load_ms, timings.prompt_ms, timings.eval_ms, response.attempts)
                    return response
                except asyncio.CancelledError:
                    log.info("planner timing account=%s purpose=%s cancelled_ms=%.1f queue_ms=%s",
                             account_id, purpose, (perf_counter() - queued_at) * 1000, self.status.last_wait_ms)
                    raise
                except Exception:
                    log.info("planner timing account=%s purpose=%s failed_ms=%.1f queue_ms=%s",
                             account_id, purpose, (perf_counter() - queued_at) * 1000, self.status.last_wait_ms)
                    raise
                finally:
                    self.status.active_account_id = None
                    self.status.completed += 1
                    if self._on_activity is not None:
                        self._on_activity(account_id)
        finally:
            if waiting:
                self.status.queued -= 1
