import asyncio
import contextlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from cogs.media import MediaCog
from cogs.song import SongCog
from media import process, transcode
from media.network import YTDLP_SAFE_ARGS

# Stand-ins for a downloader and its ffmpeg. Both report to the test over a local
# connection, which closes when they end, and end by themselves once the test closes it.
HELPER = """
import socket, sys
held = open(sys.argv[2], "wb")
link = socket.create_connection(("127.0.0.1", int(sys.argv[1])), 30)
link.sendall(b"h")
link.recv(1)
"""
DOWNLOADER = """
import socket, subprocess, sys
port, held, helper, then = sys.argv[1:]
subprocess.Popen([sys.executable, "-I", "-S", "-c", helper, port, held])
link = socket.create_connection(("127.0.0.1", int(port)), 30)
link.sendall(b"d")
if then == "wait":
    link.recv(1)
"""
# The real bot.main() without a login: start() only runs a download. Once a file
# appears the bot gets the signals, all during its shutdown; the download gets none.
BOT = """
import asyncio, os, signal, sys
import dotenv, media.state
dotenv.load_dotenv = media.state.setup_logging = lambda: None
if not hasattr(signal, "SIGHUP"):
    signal.SIGHUP = signal.SIGBREAK  # stands in for it on Windows
import bot
from media.process import run_process
async def start(self, *args, **kwargs):
    names, go, _, *cmd = sys.argv[1:]
    download = asyncio.create_task(run_process(cmd, 60))
    while not os.path.exists(go):
        await asyncio.sleep(0.02)
    for i, name in enumerate(names.split("+")):
        signum = getattr(signal, "SIG" + name)
        asyncio.get_running_loop().call_later(i * 0.05, signal.raise_signal, signum)
    await asyncio.sleep(30)
close = bot.PersonalBot.close
async def slow_close(self):
    await asyncio.sleep(0.2)
    await close(self)
    print("closed")
bot.PersonalBot.start, bot.PersonalBot.close = start, slow_close
if sys.argv[3] == "background":  # scripts start background jobs with Ctrl+C ignored
    signal.signal(signal.SIGINT, signal.SIG_IGN)
bot.main()
"""
# What a stop signal does if it was ignored, or had its own handler, before.
SIGNALS = """
import signal
import dotenv, media.state
dotenv.load_dotenv = media.state.setup_logging = lambda: None
hangup = getattr(signal, "SIGHUP", None) or signal.SIGBREAK
signal.SIGHUP = hangup  # Windows has none
import bot
def install(previous):
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    signal.signal(hangup, previous)
    bot.handle_stop_signals()
install(signal.SIG_IGN)
signal.raise_signal(hangup)
print("ignored")
install(lambda *_: print("custom"))
try:
    signal.raise_signal(signal.SIGTERM)
except KeyboardInterrupt:
    print("stopped")
signal.raise_signal(hangup)
signal.raise_signal(signal.SIGTERM)
print("still stopping")
"""
# A downloader whose helper writes down the proxy settings it was given.
HELPER_SETTINGS = """
import json, os, sys
names = ("http_proxy", "https_proxy", "no_proxy")
with open(sys.argv[1], "w") as report:
    json.dump([[k.lower(), v] for k, v in os.environ.items() if k.lower() in names], report)
"""
START_HELPER = """
import subprocess, sys
subprocess.run([sys.executable, "-I", "-S", "-c", *sys.argv[1:]])
"""
SLEEP = [sys.executable, "-I", "-S", "-c", "import time; time.sleep(30)"]
URL = "https://example.com/post"
PROXY = "http://127.0.0.1:9"
spawn = asyncio.create_subprocess_exec


class ProcessTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.held = self.folder / "video.part"
        self.links = asyncio.Queue()
        self.connections = []
        self.server = await asyncio.start_server(self.accept, "127.0.0.1", 0)
        self.port = str(self.server.sockets[0].getsockname()[1])

        # Lets a test skip ahead to a time limit; the timers themselves are real.
        self.loop = asyncio.get_running_loop()
        self.loop.set_debug(False)  # skipping ahead looks like a slow callback
        self.skipped = 0.0
        clock = self.loop.time
        self.loop.time = lambda: clock() + self.skipped

    async def asyncTearDown(self):
        for reader, writer in self.connections:
            if not reader.at_eof() and not writer.is_closing():
                writer.write_eof()  # what is still running ends now
                await self.ended(reader)
            writer.close()
        await asyncio.sleep(0.05)  # its output pipes close
        self.server.close()

    async def accept(self, reader, writer):
        self.connections.append((reader, writer))
        self.links.put_nowait((await reader.read(1), reader))

    def downloader(self, then="wait"):
        return [
            sys.executable, "-I", "-S", "-c", DOWNLOADER, self.port, str(self.held), HELPER, then,
        ]

    async def started(self):
        """Waits until both processes run; returns the connections of both."""
        async with asyncio.timeout(20):
            links = dict([await self.links.get(), await self.links.get()])
        return links[b"d"], links[b"h"]

    async def ended(self, link):
        try:
            async with asyncio.timeout(5):
                return await link.read() == b""
        except ConnectionResetError:
            return True
        except TimeoutError:
            return False

    async def assert_stopped(self, links):
        self.held.unlink()  # fails on Windows while the helper has it open
        for name, link in zip(("downloader", "helper"), links):
            self.assertTrue(await self.ended(link), f"{name} still running")

    def record_processes(self):
        procs = []

        async def launch(*cmd, **options):
            procs.append(await spawn(*cmd, **options))
            return procs[-1]

        recording = patch.object(asyncio, "create_subprocess_exec", launch)
        recording.start()
        self.addCleanup(recording.stop)
        return procs

    def assert_pipes_closed(self, proc):
        self.assertTrue(proc.stdout.at_eof() and proc.stderr.at_eof(), "a pipe is still open")

    def cogs(self):
        media, song = MediaCog.__new__(MediaCog), SongCog.__new__(SongCog)
        media.gdl_config = media.cookies_file = self.folder / "missing"
        media.bot = song.bot = SimpleNamespace(egress_proxy=SimpleNamespace(proxy_url=PROXY))
        return media, song

    def callers(self):
        """Every use of an external program: name, time limit, result on a timeout, call."""
        media, song = self.cogs()
        source = self.folder / "source.mp4"
        source.write_bytes(b"synthetic")

        def fallback(extractor):
            async def call():
                with patch("gallery_dl.extractor.find", return_value=extractor):
                    return await media.fallback_cli_download(URL, self.folder, 10)
            return call

        return [
            ("cover", 25, None, lambda: media.fetch_range_one_cover(URL, self.folder, 10)),
            ("resolve", 30, ([], None, None), lambda: media.resolve_gallery_dl(URL)),
            ("gallery-dl", 120, RuntimeError, fallback(object())),
            ("yt-dlp", 120, RuntimeError, fallback(None)),
            ("song yt-dlp", 45, None, lambda: song._download_with_ytdlp(URL, self.folder)),
            ("song ffmpeg", 25, None, lambda: song._extract_audio_clip(source, self.folder)),
            ("ffprobe", 15, None, lambda: transcode.compress_video_to_limit(source, 1)),
            ("ffmpeg", 90, (-1, "timed out"), lambda: transcode._run_proc(["ffmpeg"])),
        ]

    def replace_programs(self, stand_in=None):
        """Makes every caller start a stand-in, with the caller's own options.

        Returns the list that the original commands are added to.
        """
        commands = []

        async def launch(*cmd, **options):
            commands.append(cmd)
            return await spawn(*(stand_in or self.downloader)(), **options)

        for target in (
            patch.object(asyncio, "create_subprocess_exec", launch),
            patch("shutil.which", return_value="synthetic"),
            patch("cogs.song.validate_public_url", AsyncMock(return_value=True)),
        ):
            target.start()
            self.addCleanup(target.stop)
        return commands

    async def test_every_downloader_and_its_helper_get_only_the_proxy(self):
        commands = self.replace_programs(lambda: [
            sys.executable, "-I", "-S", "-c", START_HELPER, HELPER_SETTINGS,
            str(self.folder / f"{len(commands)}.json"),
        ])
        # Settings of the computer itself, which would lead around the proxy.
        names = ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")
        own = {**dict.fromkeys(names, "http://other"), "NO_PROXY": "*", "no_proxy": "*"}
        proxied = set()
        with patch.dict(os.environ, own):
            for name, _, _, call in self.callers():
                before = len(commands)
                with contextlib.suppress(RuntimeError):  # nothing was downloaded
                    await call()
                for number, cmd in enumerate(commands[before:], before + 1):
                    if not {"gallery_dl", "yt_dlp"} & set(cmd):
                        continue  # ffmpeg and ffprobe with local files
                    proxied.add(name)
                    refuses = YTDLP_SAFE_ARGS if "yt_dlp" in cmd else ("--blacklist", "directlink")
                    with self.subTest(name, program=cmd[2]):
                        self.assertEqual(cmd[cmd.index("--proxy") + 1], PROXY)
                        self.assertIn(" ".join(refuses), " ".join(cmd))
                        settings = json.loads((self.folder / f"{number}.json").read_text())
                        self.assertEqual({v for k, v in settings if k != "no_proxy"}, {PROXY})
                        self.assertFalse([v for k, v in settings if k == "no_proxy" and v])
        self.assertEqual(proxied, {"cover", "resolve", "gallery-dl", "yt-dlp", "song yt-dlp"})

    async def test_refused_links_start_no_downloader(self):
        commands = self.replace_programs(lambda: [sys.executable, "-c", ""])
        media, song = self.cogs()
        # The last one is public, but gallery-dl would fetch it as a plain file.
        for url in ("http://127.0.0.1/post", "http://192.168.0.1/post", "https://example.com/a.jpg"):
            with self.subTest(url):
                self.assertEqual(await media.resolve_gallery_dl(url), ([], None, None))
        self.assertIsNone(await song._download_with_ytdlp("http://127.0.0.1/post", self.folder))
        self.assertEqual(commands, [])

    async def test_cancelling_any_caller_stops_downloader_and_helper(self):
        self.replace_programs()
        for name, _, _, call in self.callers():
            with self.subTest(name):
                task = asyncio.create_task(call())
                links = await self.started()
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                await self.assert_stopped(links)

    async def test_time_limit_of_any_caller_stops_downloader_and_helper(self):
        self.replace_programs()
        cleanup = patch.object(process, "_kill_tree", wraps=process._kill_tree)
        kill_tree = cleanup.start()
        self.addCleanup(cleanup.stop)
        for name, limit, expected, call in self.callers():
            with self.subTest(name):
                task = asyncio.create_task(call())
                links = await self.started()
                kill_tree.reset_mock()
                self.skipped += limit - 10
                await asyncio.sleep(0.05)
                kill_tree.assert_not_called()  # not before its time limit
                self.skipped += 10
                done, _ = await asyncio.wait({task}, timeout=10)
                self.assertTrue(done, "still waiting for the helper")
                if expected is RuntimeError:
                    with self.assertRaisesRegex(RuntimeError, "timed out after 2 minutes"):
                        await task
                else:
                    self.assertEqual(await task, expected)
                await self.assert_stopped(links)

    async def test_other_processes_are_left_alone(self):
        tasks, links = [], []
        for name in ("one.part", "two.part"):
            self.held = self.folder / name
            tasks.append(asyncio.create_task(process.run_process(self.downloader(), 60)))
            links.append(await self.started())
        for i in (1, 0):
            self.held = self.folder / ("one.part", "two.part")[i]
            tasks[i].cancel()
            with self.assertRaises(asyncio.CancelledError):
                await tasks[i]
            await self.assert_stopped(links[i])
            if i == 1:
                self.assertFalse(tasks[0].done())
                self.assertFalse(any(link.at_eof() for link in links[0]))

    async def test_shutdown_during_cleanup_still_stops_both(self):
        begun, release = asyncio.Event(), threading.Event()
        self.addCleanup(release.set)
        kill_tree = process._kill_tree

        def slow_kill(proc):
            self.loop.call_soon_threadsafe(begun.set)
            release.wait(20)
            kill_tree(proc)

        with patch.object(process, "_kill_tree", slow_kill):
            task = asyncio.create_task(process.run_process(self.downloader(), 60))
            links = await self.started()
            self.skipped += 60
            await asyncio.wait_for(begun.wait(), 5)
            for _ in range(2):
                # What asyncio.run does with everything that is still running.
                for running in asyncio.all_tasks() - {asyncio.current_task()}:
                    running.cancel()
                await asyncio.sleep(0.01)
            self.assertFalse(task.done(), "returned before the processes were stopped")
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
        await self.assert_stopped(links)

    async def test_pipe_error_stops_downloader_and_helper(self):
        procs = self.record_processes()
        task = asyncio.create_task(process.run_process(self.downloader(), 60))
        links = await self.started()
        error = OSError("pipe read failed")
        procs[0].stdout.set_exception(error)
        with self.assertNoLogs("caim.process"), self.assertRaises(OSError) as raised:
            await task
        self.assertIs(raised.exception, error)
        await self.assert_stopped(links)

    async def test_cancelling_during_start_leaves_no_process(self):
        # asyncio itself stops a process whose start is cancelled; later steps are ours.
        popens = []
        init = subprocess.Popen.__init__

        def record(popen, *args, **kwargs):
            init(popen, *args, **kwargs)
            if args[0][0] == sys.executable:
                popens.append(popen)

        with patch.object(subprocess.Popen, "__init__", record):
            for steps in range(12):
                task = asyncio.create_task(process.run_process(SLEEP, 60))
                for _ in range(steps):
                    await asyncio.sleep(0)
                task.cancel()
                with self.subTest(steps=steps), self.assertRaises(asyncio.CancelledError):
                    await task
        self.assertGreater(len(popens), 5)
        for popen in popens:
            self.assertIsNotNone(popen.wait(5))

    async def test_downloader_failure_is_reported_without_cleanup(self):
        code = "import sys; print('out'); sys.stderr.write('bad link'); sys.exit(3)"
        with patch.object(process, "_kill_tree") as kill_tree:
            result = await process.run_process([sys.executable, "-c", code], 60)
        self.assertEqual((result[0], result[1].strip(), result[2]), (3, b"out", b"bad link"))
        kill_tree.assert_not_called()

    async def test_helper_that_outlives_its_downloader(self):
        task = asyncio.create_task(process.run_process(self.downloader(then="exit"), 60))
        downloader, helper = await self.started()
        self.assertTrue(await self.ended(downloader))
        self.assertFalse(task.done(), "the helper still has the output pipes")
        self.skipped += 60
        if os.name == "nt":
            # Nothing links the helper to a downloader that is already gone.
            with (
                patch("media.process.subprocess.run") as taskkill,
                patch.object(process, "CLEANUP_TIMEOUT", 0.2),
                self.assertLogs("caim.process", "WARNING"),
                self.assertRaises(TimeoutError),
            ):
                await task
            taskkill.assert_not_called()
        else:
            with self.assertNoLogs("caim.process"), self.assertRaises(TimeoutError):
                await task
            self.assertTrue(await self.ended(helper))

    async def test_waits_for_the_pipes_of_a_helper_that_ends_late(self):
        # killpg returns before the helper is gone. The helper ending 0.1 s later stands in
        # for that, so that Windows runs this too.
        procs = self.record_processes()
        task = asyncio.create_task(process.run_process(self.downloader(then="exit"), 60))
        downloader, helper = await self.started()
        self.assertTrue(await self.ended(downloader))
        end = next(writer for reader, writer in self.connections if reader is helper).write_eof

        def kill_tree(proc):
            self.loop.call_soon_threadsafe(self.loop.call_later, 0.1, end)

        self.skipped += 60
        with patch.object(process, "_kill_tree", kill_tree), self.assertNoLogs("caim.process"):
            with self.assertRaises(TimeoutError):
                await task
        self.assert_pipes_closed(procs[0])
        await self.assert_stopped((downloader, helper))

    async def test_cancelling_while_waiting_for_pipes(self):
        task = asyncio.create_task(process.run_process(self.downloader(then="exit"), 60))
        downloader, _ = await self.started()
        self.assertTrue(await self.ended(downloader))
        self.skipped += 60
        with patch.object(process, "_kill_tree"):  # the helper keeps the pipes open
            await asyncio.wait({task}, timeout=0.2)
            self.assertFalse(task.done(), "did not wait for the pipes")
            task.cancel()
            done, _ = await asyncio.wait({task}, timeout=2)
        self.assertTrue(done and task.cancelled())

    async def test_unread_output_does_not_keep_the_pipes_open(self):
        # asyncio stops reading once enough output is waiting that nobody collects.
        code = "import sys\nwhile True: sys.stdout.write('x' * 4096)"
        procs = self.record_processes()
        kill_tree, full = process._kill_tree, threading.Event()

        def kill_when_full(proc):
            full.wait(5)
            kill_tree(proc)

        with patch.object(process, "_kill_tree", kill_when_full):
            task = asyncio.create_task(process.run_process([sys.executable, "-c", code], 60))
            while not procs:
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.3)
            task.cancel()
            self.loop.call_later(0.3, full.set)
            with self.assertNoLogs("caim.process"), self.assertRaises(asyncio.CancelledError):
                await task
        self.assert_pipes_closed(procs[0])

    async def test_helper_that_cannot_be_stopped_does_not_block_the_caller(self):
        broken = (
            patch("media.process.subprocess.run", side_effect=FileNotFoundError("taskkill"))
            if os.name == "nt"
            else patch("media.process.os.killpg", side_effect=PermissionError)
        )
        self.assertEqual(process.CLEANUP_TIMEOUT, 5)
        with broken, patch.object(process, "CLEANUP_TIMEOUT", 0.2):
            task = asyncio.create_task(process.run_process(self.downloader(), 60))
            downloader, helper = await self.started()
            task.cancel()
            with self.assertLogs("caim.process", "WARNING") as logs:
                done, _ = await asyncio.wait({task}, timeout=3)
        self.assertTrue(done, "still waiting for the pipes of the helper")
        self.assertTrue(task.cancelled())
        self.assertEqual(len(logs.records), 2)
        self.assertTrue(await self.ended(downloader))
        self.assertFalse(helper.at_eof())

    async def run_bot(self, code, *args):
        return await spawn(
            sys.executable, "-W", "ignore", "-c", code, *args,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=Path(process.__file__).parent.parent,
            env={**os.environ, "DISCORD_TOKEN": "placeholder"},
        )

    async def test_stop_signals_shut_the_bot_down_with_its_downloads(self):
        for names, how in (
            ("INT+INT", "terminal"),
            ("TERM+HUP+TERM", "terminal"),
            ("HUP+TERM+HUP", "terminal"),
            ("TERM+HUP", "background"),
        ):
            with self.subTest(names, how=how):
                go = self.folder / (names + how)
                bot = await self.run_bot(BOT, names, str(go), how, *self.downloader())
                links = await self.started()
                go.touch()
                out, err = await asyncio.wait_for(bot.communicate(), 20)
                self.assertEqual(bot.returncode, 0, err.decode())
                if names != "INT+INT":  # a second Ctrl+C is meant to skip the rest
                    self.assertEqual(out.strip(), b"closed")
                await self.assert_stopped(links)

    async def test_ignored_and_custom_signals_are_kept(self):
        out, err = await (await self.run_bot(SIGNALS)).communicate()
        self.assertEqual(
            out.decode().splitlines(), ["ignored", "stopped", "custom", "still stopping"],
            err.decode(),
        )

    async def test_posix_calls_simulated(self):
        # Only checks which calls are made. On Linux and macOS the tests above use them.
        proc = Mock(pid=4321, returncode=0, communicate=AsyncMock(return_value=(b"", b"")))
        with patch.object(asyncio, "create_subprocess_exec", AsyncMock(return_value=proc)) as start:
            await process.run_process(["synthetic"], 60)
        self.assertIs(start.await_args.kwargs["start_new_session"], True)
        posix = SimpleNamespace(name="posix", killpg=Mock())
        with (
            patch.object(process, "os", posix),
            patch.object(process, "signal", SimpleNamespace(SIGKILL=9)),
        ):
            process._kill_tree(proc)
        posix.killpg.assert_called_once_with(4321, 9)


if __name__ == "__main__":
    unittest.main()
