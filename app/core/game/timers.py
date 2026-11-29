"""Named in-process timers, one set per room.

Each timer carries a token. The deadline and token are saved with the game
state, so a timer that fires after being replaced or cancelled is ignored, and
timers can be re-armed with their remaining time after a restart.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from uuid import UUID

logger = logging.getLogger(__name__)

TimerCallback = Callable[[UUID, str, str], Awaitable[None]]


class TimerScheduler:
    def __init__(self) -> None:
        self._tasks: dict[tuple[UUID, str], asyncio.Task] = {}

    def schedule(
        self, room_id: UUID, name: str, token: str, delay: float, callback: TimerCallback
    ) -> None:
        self.cancel(room_id, name)
        key = (room_id, name)

        async def run() -> None:
            try:
                await asyncio.sleep(max(0.0, delay))
                # Drop ourselves first so the callback can schedule the same name again.
                if self._tasks.get(key) is asyncio.current_task():
                    self._tasks.pop(key, None)
                await callback(room_id, name, token)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("game timer %s failed in room %s", name, room_id)

        self._tasks[key] = asyncio.create_task(run())

    def cancel(self, room_id: UUID, name: str) -> None:
        task = self._tasks.pop((room_id, name), None)
        if task is not None and task is not asyncio.current_task():
            task.cancel()

    def cancel_room(self, room_id: UUID) -> None:
        for key in [key for key in self._tasks if key[0] == room_id]:
            self.cancel(*key)

    def pending(self, room_id: UUID) -> list[str]:
        return sorted(name for (rid, name) in self._tasks if rid == room_id)
