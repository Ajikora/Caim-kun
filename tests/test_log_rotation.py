import io
import logging
import re
import sys
import tempfile
import unittest
from logging.handlers import RotatingFileHandler
from pathlib import Path
from unittest.mock import patch

import discord

import media.state as state

MAX_BYTES = 512 * 1024


class LogRotationTests(unittest.TestCase):
    """Writes real log files in a temporary folder, set up the way the bot does it."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.log = Path(temp.name) / "caim.log"
        for name in ("caim", "discord"):
            logger = logging.getLogger(name)
            self.addCleanup(self.restore, logger, logger.handlers, logger.level, logger.propagate)
            logger.handlers = []
        # logging reports a record it could not write here instead of raising
        failed = patch.object(logging.Handler, "handleError")
        self.write_failed = failed.start()
        self.addCleanup(failed.stop)

    @staticmethod
    def restore(logger, handlers, level, propagate):
        for handler in logger.handlers:
            handler.close()
        logger.handlers = handlers
        logger.setLevel(level)
        logger.propagate = propagate

    def start_logging(self):
        with (
            patch.object(state, "LOGS_DIR", self.log.parent),
            patch.object(state, "LOG_FILE", self.log),
            patch.object(sys, "stdout", io.StringIO()),
        ):
            state.setup_logging()
        # bot.run() does this next, which lets discord.py's INFO records through
        discord.utils.setup_logging(handler=logging.NullHandler(), root=False)

    def write_records(self, count, warn_every=None):
        """Logs numbered 1 KB records, every warn_every-th one as a discord.py warning."""
        for number in range(count):
            text = f"record {number} " + "x" * 1000
            if warn_every and number % warn_every == 0:
                logging.getLogger("discord.gateway").warning(text)
            else:
                logging.getLogger("caim.media").info(text)

    def log_files(self):
        """The log files that exist, oldest first."""
        names = ("caim.log.2", "caim.log.1", "caim.log")
        return [path for name in names if (path := self.log.with_name(name)).exists()]

    def kept_records(self):
        text = "".join(path.read_text(encoding="utf-8") for path in self.log_files())
        return [int(number) for number in re.findall(r": record (\d+) ", text)]

    def assert_all_written(self):
        self.assertEqual(self.write_failed.call_count, 0, "some records could not be written")

    def check_two_rotations(self, warn_every):
        # 1300 records rotate the log twice and still fit in caim.log and its two backups
        self.start_logging()
        self.write_records(1300, warn_every)

        self.assert_all_written()
        self.assertEqual(len(self.log_files()), 3)
        self.assertEqual(self.kept_records(), list(range(1300)))

    def test_no_record_is_lost_while_discord_py_is_quiet(self):
        self.check_two_rotations(warn_every=None)

    def test_no_record_is_lost_when_discord_py_warns(self):
        self.check_two_rotations(warn_every=300)

    def test_repeated_rotation_drops_only_the_oldest_records(self):
        self.start_logging()
        self.write_records(4000, warn_every=7)

        self.assert_all_written()
        kept = self.kept_records()
        self.assertEqual(kept, list(range(kept[0], 4000)))
        self.assertGreater(len(kept), 1000)
        self.assertEqual(len(list(self.log.parent.iterdir())), 3)
        for path in self.log_files():
            self.assertLessEqual(path.stat().st_size, MAX_BYTES)

    def test_a_full_log_from_an_earlier_run_is_rotated(self):
        earlier = "earlier line\n" * (MAX_BYTES // 13)
        self.log.write_text(earlier, encoding="utf-8", newline="")
        self.start_logging()
        logging.getLogger("caim.bot").info("logged in")
        logging.getLogger("discord.gateway").warning("heartbeat blocked")

        self.assert_all_written()
        self.assertEqual(self.log.with_name("caim.log.1").read_text(encoding="utf-8"), earlier)
        lines = self.log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].endswith("[INFO] caim.bot: logged in"), lines[0])
        self.assertTrue(lines[1].endswith("[WARNING] discord.gateway: heartbeat blocked"), lines[1])

    def test_only_warnings_of_discord_py_are_written(self):
        self.start_logging()
        logging.getLogger("discord").info("library info")
        logging.getLogger("discord.client").info("client info")
        logging.getLogger("discord.client").warning("client warning")
        logging.getLogger("discord").error("library error")
        logging.getLogger("caim.media").info("caim info")

        text = self.log.read_text(encoding="utf-8")
        written = [line.split(": ", 1)[1] for line in text.splitlines()]
        self.assertEqual(written, ["client warning", "library error", "caim info"])

    def test_setting_up_twice_keeps_one_open_file(self):
        self.start_logging()
        self.start_logging()
        logging.getLogger("caim.media").info("caim info")
        logging.getLogger("discord.client").warning("client warning")

        handlers = {
            handler
            for name in ("caim", "discord")
            for handler in logging.getLogger(name).handlers
            if isinstance(handler, RotatingFileHandler)
        }
        self.assertEqual(len(handlers), 1)
        self.assertEqual(len(self.log.read_text(encoding="utf-8").splitlines()), 2)


if __name__ == "__main__":
    unittest.main()
