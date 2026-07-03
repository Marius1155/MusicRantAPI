from __future__ import annotations

import asyncio
import logging

from starlette.concurrency import run_in_threadpool

logger = logging.getLogger(__name__)

_pending: set[asyncio.Task] = set()


def _run_inline(fn, *args, **kwargs) -> None:
    try:
        fn(*args, **kwargs)
    except Exception:
        logger.warning("task enqueue failed", exc_info=True)


def run_bg(fn, *args, **kwargs) -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        _run_inline(fn, *args, **kwargs)
        return

    async def _bg() -> None:
        try:
            await run_in_threadpool(lambda: fn(*args, **kwargs))
        except Exception:
            logger.warning("task enqueue failed", exc_info=True)

    task = loop.create_task(_bg())
    _pending.add(task)
    task.add_done_callback(_pending.discard)
