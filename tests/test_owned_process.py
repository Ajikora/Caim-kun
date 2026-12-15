import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from media import transcode as media
from media import process


class SubprocessTests(unittest.IsolatedAsyncioTestCase):
    async def test_pipe_read_failure_reaps_child(self):
        child = await process.create_process(
            sys._base_executable, "-c", "import time; time.sleep(10)",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            error = OSError("pipe read failed")
            child.stdout.set_exception(error)
            with self.assertRaises(OSError) as raised:
                await process.communicate(child, 2)
            self.assertIs(raised.exception, error)
            self.assertIsNotNone(child.returncode)
        finally:
            if child.returncode is None:
                child.kill()
            await asyncio.wait_for(child.wait(), 2)

    async def test_cancel_before_creation_returns_handle(self):
        spawn = asyncio.create_subprocess_exec
        started = asyncio.Event()
        release = asyncio.Event()
        children = []

        async def launch(*args, **kwargs):
            child = await spawn(*args, **kwargs)
            children.append(child)
            started.set()
            await asyncio.wait_for(release.wait(), 3)
            return child

        with patch.object(asyncio, "create_subprocess_exec", launch):
            task = asyncio.create_task(media._run_proc([
                sys._base_executable, "-c", "import time; time.sleep(8)"
            ]))
            try:
                await asyncio.wait_for(started.wait(), 3)
                task.cancel()
                await asyncio.sleep(0)
                task.cancel()
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 3)
                self.assertIsNotNone(children[0].returncode)
            finally:
                release.set()
                for child in children:
                    if child.returncode is None:
                        child.kill()
                    await asyncio.wait_for(child.wait(), 2)

    async def test_stalled_wait_exhausts_cleanup_budget(self):
        proc = Mock(returncode=None)
        proc.communicate = asyncio.Event().wait
        proc.wait = asyncio.Event().wait
        self.assertEqual(process.CLEANUP_TIMEOUT, 5)
        with patch.object(process, "CLEANUP_TIMEOUT", 0.05), self.assertLogs("caim.process", "WARNING"):
            with self.assertRaises(TimeoutError):
                async with asyncio.timeout(1) as outer:
                    await process.communicate(proc, 0.01)
            self.assertFalse(outer.expired())
        proc.kill.assert_called_once()

    async def test_cancel_reaps_only_the_owned_child(self):
        executable = sys._base_executable
        spawn = asyncio.create_subprocess_exec
        children = []

        async def launch(*args, **kwargs):
            child = await spawn(*args, **kwargs)
            children.append(child)
            return child

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            ready = folder / "ready"
            held = folder / "held"
            held.touch()
            # The sibling uses the same executable and is independently owned.
            sibling = await spawn(executable, "-c", "import time; time.sleep(10)")
            code = (
                "import pathlib, sys, time; f = open(sys.argv[1], 'rb'); "
                "pathlib.Path(sys.argv[2]).touch(); time.sleep(10)"
            )
            try:
                with patch.object(asyncio, "create_subprocess_exec", launch):
                    task = asyncio.create_task(media._run_proc(
                        [executable, "-c", code, str(held), str(ready)], timeout=8
                    ))
                    try:
                        async with asyncio.timeout(4):
                            while not ready.exists():
                                await asyncio.sleep(0.01)
                    finally:
                        task.cancel()
                        with self.assertRaises(asyncio.CancelledError):
                            await asyncio.wait_for(task, 8)
                self.assertIsNotNone(children[0].returncode)
                self.assertIsNone(sibling.returncode)
                held.rename(folder / "released")
            finally:
                for child in [sibling, *children]:
                    if child.returncode is None:
                        child.kill()
                    await asyncio.wait_for(child.wait(), 4)

    async def test_timeout_waits_for_child_cleanup(self):
        proc = Mock(returncode=None)
        async def communicate():
            await asyncio.Future()
        proc.communicate = communicate
        proc.wait = AsyncMock(return_value=1)
        with patch.object(asyncio, "create_subprocess_exec", AsyncMock(return_value=proc)):
            self.assertEqual(await media._run_proc(["synthetic"], 0.01), (-1, "timed out"))
        proc.kill.assert_called_once()
        proc.wait.assert_awaited_once()

    async def test_timeout_after_parent_exits_with_inherited_pipes(self):
        executable = sys._base_executable
        code = (
            "import subprocess, sys; "
            "subprocess.Popen([sys.executable, '-c', "
            "'import time; time.sleep(0.8)'], stdout=sys.stdout, stderr=sys.stderr)"
        )
        child = await asyncio.create_subprocess_exec(
            executable, "-c", code,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            async with asyncio.timeout(3):
                while child.returncode is None:
                    await asyncio.sleep(0.01)
            self.assertEqual(child.returncode, 0)
            with (
                patch.object(asyncio, "create_subprocess_exec", AsyncMock(return_value=child)),
                patch.object(child, "kill", side_effect=AssertionError("parent already exited")),
            ):
                self.assertEqual(await asyncio.wait_for(media._run_proc(["synthetic"], 0.02), 2), (-1, "timed out"))
        finally:
            await asyncio.wait_for(child.communicate(), 3)

    async def test_cancellation_survives_repeated_cancel_and_wait_error(self):
        started = asyncio.Event()
        waiting = asyncio.Event()
        release = asyncio.Event()
        proc = Mock(returncode=None)

        async def communicate():
            started.set()
            await asyncio.Future()

        async def wait():
            waiting.set()
            await release.wait()
            raise OSError("pipe cleanup")

        proc.communicate = communicate
        proc.wait = wait
        with patch.object(asyncio, "create_subprocess_exec", AsyncMock(return_value=proc)):
            task = asyncio.create_task(media._run_proc(["synthetic"]))
            await asyncio.wait_for(started.wait(), 1)
            task.cancel()
            await asyncio.wait_for(waiting.wait(), 1)
            task.cancel()
            await asyncio.sleep(0)
            self.assertFalse(task.done())
            release.set()
            with self.assertLogs("caim.process", "WARNING"), self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(task, 1)
        proc.kill.assert_called_once()
