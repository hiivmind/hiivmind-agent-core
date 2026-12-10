"""Function tools run in a thread, and a cancelled caller waits for the thread (runtime design §3.2, RT-4)."""

import asyncio
import threading

import pytest

from agent_core.core.threads import in_thread


async def test_the_function_runs_off_the_loop_thread():
    assert await in_thread(threading.get_ident) != threading.get_ident()


async def test_a_raising_function_raises_in_the_caller():
    def broken():
        raise ValueError("no")

    with pytest.raises(ValueError, match="no"):
        await in_thread(broken)


async def test_a_cancelled_call_returns_only_after_its_function_ends():   # SS-15, SS-16: nothing runs on after a stop
    release, ended = threading.Event(), threading.Event()

    def held():
        release.wait(5)
        ended.set()

    task = asyncio.ensure_future(in_thread(held))
    await asyncio.sleep(0.05)
    task.cancel()
    threading.Timer(0.2, release.set).start()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert ended.is_set()


async def test_a_call_cancelled_twice_still_returns_only_after_its_function_ends():   # final review 2; _all_or_none cancels again
    release, ended = threading.Event(), threading.Event()

    def held():
        release.wait(5)
        ended.set()

    task = asyncio.ensure_future(in_thread(held))
    await asyncio.sleep(0.05)
    task.cancel()
    await asyncio.sleep(0.05)
    task.cancel()
    threading.Timer(0.3, release.set).start()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert ended.is_set()
