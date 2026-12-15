"""Timeout and cancellation handling for piped media subprocesses."""

import asyncio
import logging

logger = logging.getLogger("caim.process")
CLEANUP_TIMEOUT = 5.0


async def _stop_process(proc: asyncio.subprocess.Process) -> None:
    try:
        if proc.returncode is None:
            proc.kill()
    except ProcessLookupError:
        pass
    except OSError:
        logger.warning("Could not stop media process", exc_info=True)

    # Descendants may keep inherited pipes open after the direct child exits.
    try:
        await asyncio.wait_for(proc.wait(), CLEANUP_TIMEOUT)
    except (TimeoutError, OSError):
        logger.warning("Could not finish media process cleanup", exc_info=True)


async def _finish_cleanup(proc: asyncio.subprocess.Process) -> None:
    cleanup = asyncio.create_task(_stop_process(proc))
    cancelled = False
    while not cleanup.done():
        try:
            await asyncio.wait({cleanup})
        except asyncio.CancelledError:
            cancelled = True
    cleanup.result()
    if cancelled:
        raise asyncio.CancelledError


async def create_process(*args, **kwargs) -> asyncio.subprocess.Process:
    creation = asyncio.create_task(asyncio.create_subprocess_exec(*args, **kwargs))
    try:
        await asyncio.wait({creation})
    except asyncio.CancelledError:
        # Creation can already own OS handles before it returns the Process.
        while not creation.done():
            try:
                await asyncio.wait({creation})
            except asyncio.CancelledError:
                continue
        if not creation.cancelled():
            if (error := creation.exception()) is None:
                await _finish_cleanup(creation.result())
            else:
                logger.warning("Process creation failed during cancellation", exc_info=error)
        raise
    return creation.result()


async def communicate(proc: asyncio.subprocess.Process, timeout: float) -> tuple[bytes, bytes]:
    try:
        return await asyncio.wait_for(proc.communicate(), timeout)
    except (OSError, asyncio.CancelledError):
        # TimeoutError and pipe I/O errors can both leave the child running.
        await _finish_cleanup(proc)
        raise
