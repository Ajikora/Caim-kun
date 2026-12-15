"""Timeout and cancellation handling for piped media subprocesses."""

import asyncio
import logging

logger = logging.getLogger("caim.process")


async def communicate(proc: asyncio.subprocess.Process, timeout: float) -> tuple[bytes, bytes]:
    try:
        return await asyncio.wait_for(proc.communicate(), timeout)
    except (TimeoutError, asyncio.CancelledError):
        # Signal only the process represented by this handle.
        try:
            if proc.returncode is None:
                proc.kill()
        except ProcessLookupError:
            pass
        except OSError:
            logger.warning("Could not stop media process", exc_info=True)

        # A descendant can inherit the pipes and delay wait() beyond child exit.
        cleanup = asyncio.create_task(asyncio.wait_for(proc.wait(), 5))
        cancelled = False
        while not cleanup.done():
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                cancelled = True
            except (TimeoutError, OSError):
                break
        try:
            cleanup.result()
        except (TimeoutError, OSError):
            logger.warning("Could not finish media process cleanup", exc_info=True)
        if cancelled:
            raise asyncio.CancelledError
        raise
