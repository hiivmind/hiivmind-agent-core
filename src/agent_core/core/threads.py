"""A function tool runs in a thread, so that it stalls only its own unit (runtime design §3.2, RT-4; backlog 36)."""

import asyncio
import contextvars
import functools
from collections.abc import Callable
from typing import TypeVar

T = TypeVar("T")


async def in_thread(fn: Callable[..., T], /, *args: object, **kwargs: object) -> T:
    """`fn(*args, **kwargs)` in the loop's default executor: its value, or what it raised. A cancelled caller waits for
    `fn` to return before the cancellation goes on, so that nothing of a stopped run is still running when it has unwound
    (SS-15, SS-16): a thread cannot be stopped."""
    call = functools.partial(contextvars.copy_context().run, fn, *args, **kwargs)
    future = asyncio.get_running_loop().run_in_executor(None, call)
    try:
        return await asyncio.shield(future)
    except asyncio.CancelledError:
        while not future.done():   # a caller cancelled again (a fan-out's cleanup does) still waits for the thread
            try:
                await asyncio.wait({future})
            except asyncio.CancelledError:
                continue
        raise
