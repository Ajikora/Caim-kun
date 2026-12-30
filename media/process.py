"""Runs downloaders and converters, and stops them together with everything they started."""

import asyncio
import logging
import os
import signal
import subprocess

logger = logging.getLogger("caim.process")
CLEANUP_TIMEOUT = 5.0


def _kill_tree(proc: asyncio.subprocess.Process) -> None:
    """Kills proc and its helpers, such as the ffmpeg that yt-dlp starts."""
    try:
        if os.name != "nt":
            # run_process made proc the leader of a group that its helpers belong to.
            os.killpg(proc.pid, signal.SIGKILL)
        elif proc.returncode is None:
            # Finds helpers through their parent, so it has to run before the parent is gone.
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=CLEANUP_TIMEOUT,
            )
    except (OSError, subprocess.SubprocessError):
        logger.warning("Could not stop the helpers of a media process", exc_info=True)


async def _stop(proc: asyncio.subprocess.Process) -> None:
    # taskkill can take a moment, so it runs in a thread. Another cancellation, as at
    # shutdown, must not interrupt it and is raised once the processes are stopped.
    killing = asyncio.get_running_loop().run_in_executor(None, _kill_tree, proc)
    cancelled = False
    while not killing.done():
        try:
            await asyncio.wait({killing})
        except asyncio.CancelledError:
            cancelled = True

    try:
        if proc.returncode is None:
            proc.kill()  # in case the tree could not be stopped
        # wait() alone can return while a helper still has the pipes open, and unread output
        # keeps them open too. A pipe error was raised before and is not raised again here.
        await asyncio.wait_for(
            asyncio.gather(proc.communicate(), proc.wait(), return_exceptions=True),
            CLEANUP_TIMEOUT,
        )
    except ProcessLookupError:
        pass
    except OSError:  # includes TimeoutError
        logger.warning("Could not finish media process cleanup", exc_info=True)
    if cancelled:
        raise asyncio.CancelledError


async def run_process(
    cmd: list[str], timeout: float, env: dict[str, str] | None = None
) -> tuple[int, bytes, bytes]:
    """Runs cmd and returns its exit code, stdout and stderr.

    env replaces the environment of cmd and of the programs it starts.

    On a timeout (raises TimeoutError), cancellation or pipe error, cmd and the
    programs it started are stopped first, so their files can be deleted.
    """
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
        start_new_session=True,  # for os.killpg; ignored on Windows
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout)
    except (Exception, asyncio.CancelledError):
        await _stop(proc)
        raise
    return proc.returncode, stdout, stderr
