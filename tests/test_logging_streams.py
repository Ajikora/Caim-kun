"""Console log lines must survive an output that cannot encode every character."""

import contextlib
import io
import logging
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from media import state

MESSAGE = "[Media] Ca\u00f1\u00f3n \u96ea\u306e\u52d5\u753b \U0001f600 done"


class ConsoleLoggingTests(unittest.TestCase):
    def setUp(self):
        tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_dir.cleanup)
        self.folder = Path(tmp_dir.name)

    @contextlib.contextmanager
    def logging_to(self, stream):
        """Sets up the bot's logging with the stream as sys.stdout, and collects stderr."""
        caim, discord = logging.getLogger("caim"), logging.getLogger("discord")
        with (
            patch.object(state, "LOGS_DIR", self.folder),
            patch.object(state, "LOG_FILE", self.folder / "caim.log"),
            patch.object(caim, "handlers", []),
            patch.object(discord, "handlers", []),
            patch.object(caim, "level", caim.level),
            patch.object(caim, "propagate", caim.propagate),
            contextlib.redirect_stdout(stream),
            contextlib.redirect_stderr(io.StringIO()) as errors,
        ):
            try:
                yield state.setup_logging(), errors
            finally:
                for handler in caim.handlers + discord.handlers:
                    handler.close()

    def log_file(self) -> str:
        return (self.folder / "caim.log").read_text(encoding="utf-8")

    def test_only_characters_the_encoding_lacks_are_escaped(self):
        for encoding, expected in {
            "cp1252": "[Media] Ca\u00f1\u00f3n \\u96ea\\u306e\\u52d5\\u753b \\U0001f600 done\n",
            "cp852": "[Media] Ca\\xf1\u00f3n \\u96ea\\u306e\\u52d5\\u753b \\U0001f600 done\n",
            "cp932": "[Media] Ca\\xf1\\xf3n \u96ea\u306e\u52d5\u753b \\U0001f600 done\n",
            "utf-8": MESSAGE + "\n",
        }.items():
            with self.subTest(encoding):
                output = io.BytesIO()
                stream = io.TextIOWrapper(output, encoding=encoding, newline="\n")
                with self.logging_to(stream) as (logger, errors):
                    logger.info(MESSAGE)
                self.assertEqual(output.getvalue().decode(encoding), expected)
                self.assertEqual(errors.getvalue(), "")
                self.assertTrue(self.log_file().endswith(f": {MESSAGE}\n"))

    def test_a_stream_without_an_encoding_gets_the_original_text(self):
        stream = io.StringIO()
        with self.logging_to(stream) as (logger, errors):
            logger.info(MESSAGE)
        self.assertEqual((stream.getvalue(), errors.getvalue()), (MESSAGE + "\n", ""))

    def test_tracebacks_are_escaped_only_on_the_console(self):
        output = io.BytesIO()
        stream = io.TextIOWrapper(output, encoding="cp1252")  # closes output once it is unused
        with self.logging_to(stream) as (logger, errors):
            try:
                raise ValueError("bad title \u96ea")
            except ValueError:
                logger.exception("Processing failed")
        self.assertIn(b"ValueError: bad title \\u96ea", output.getvalue())
        self.assertIn("ValueError: bad title \u96ea", self.log_file())
        self.assertEqual(errors.getvalue(), "")

    def test_other_logging_errors_are_still_reported(self):
        with self.logging_to(io.TextIOWrapper(io.BytesIO(), encoding="cp1252")) as (logger, errors):
            logger.info("%d files", "\u96ea")
        self.assertIn("TypeError", errors.getvalue())

        class BrokenStream(io.StringIO):
            def write(self, text):
                raise OSError("output closed")

        with self.logging_to(BrokenStream()) as (logger, errors):
            logger.info(MESSAGE)
        self.assertIn("OSError: output closed", errors.getvalue())

    def test_the_global_stream_is_left_alone(self):
        stream = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
        with self.logging_to(stream) as (logger, _):
            logger.info(MESSAGE)
            self.assertIs(sys.stdout, stream)
            self.assertEqual((stream.encoding, stream.errors), ("cp1252", "strict"))
            with self.assertRaises(UnicodeEncodeError):
                print("\u96ea")

    def test_setting_up_twice_prints_each_line_once(self):
        stream = io.StringIO()
        with self.logging_to(stream) as (logger, _):
            state.setup_logging()
            logger.info("once")
        self.assertEqual(stream.getvalue(), "once\n")

    def test_redirected_output_of_a_real_process_is_complete(self):
        code = (
            "from media.state import setup_logging\n"
            "logger = setup_logging()\n"
            f"for text in ('first', {ascii(MESSAGE)}, 'last'): logger.info(text)"
        )
        env = os.environ | {
            "PYTHONIOENCODING": "cp1252",
            "PYTHONPATH": str(Path(state.__file__).parents[1]),
        }
        with (self.folder / "output.txt").open("wb") as output:
            result = subprocess.run(
                [sys.executable, "-c", code],
                cwd=self.folder, env=env, stdout=output, stderr=subprocess.PIPE, timeout=30,
            )
        self.assertEqual((result.returncode, result.stderr), (0, b""))
        self.assertEqual(
            (self.folder / "output.txt").read_text(encoding="cp1252").splitlines(),
            ["first", "[Media] Ca\u00f1\u00f3n \\u96ea\\u306e\\u52d5\\u753b \\U0001f600 done", "last"],
        )
        log = (self.folder / "logs" / "caim.log").read_text(encoding="utf-8").splitlines()
        self.assertEqual([line.split(": ", 1)[1] for line in log], ["first", MESSAGE, "last"])


if __name__ == "__main__":
    unittest.main()
