import io
import logging
import tempfile
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from media import state


@contextmanager
def captured_logging(stream):
    caim = logging.getLogger("caim")
    discord = logging.getLogger("discord")
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "caim.log"
        with (
            patch.object(state, "LOG_FILE", path),
            patch.object(state, "LOGS_DIR", path.parent),
            patch.object(caim, "handlers", []),
            patch.object(discord, "handlers", []),
            patch.object(caim, "level", caim.level),
            patch.object(caim, "propagate", caim.propagate),
            redirect_stdout(stream),
            redirect_stderr(io.StringIO()) as errors,
        ):
            try:
                yield state.setup_logging(), path
            finally:
                for handler in caim.handlers + discord.handlers:
                    handler.close()
            if errors.getvalue():
                raise AssertionError(errors.getvalue())


class ConsoleTests(unittest.TestCase):
    def test_strict_console_preserves_original_log_message(self):
        message = "cover \u20ac \u00f1 \u0141 \u96ea"
        for encoding in ("cp1252", "cp852", "utf-8"):
            with self.subTest(encoding=encoding):
                data = io.BytesIO()
                with io.TextIOWrapper(data, encoding=encoding, newline="\n") as stream:
                    with captured_logging(stream) as (logger, path):
                        logger.info(message)
                        self.assertIn(message, path.read_text(encoding="utf-8"))
                        self.assertEqual(data.getvalue(), (message + "\n").encode(encoding, "backslashreplace"))

    def test_writer_without_encoding_attribute(self):
        class Writer:
            def write(self, text):
                data.extend(text.encode("ascii"))

            def flush(self):
                pass

        data = bytearray()
        with captured_logging(Writer()) as (logger, path):
            logger.info("\u96ea")
            self.assertEqual(data, b"\\u96ea\n")
            self.assertIn("\u96ea", path.read_text(encoding="utf-8"))

    def test_exception_can_be_reported_to_strict_stream(self):
        data = io.BytesIO()
        with io.TextIOWrapper(data, encoding="cp1252") as stream:
            with captured_logging(stream) as (logger, path):
                with self.assertRaisesRegex(ValueError, "original"):
                    try:
                        raise ValueError("original \u96ea")
                    except ValueError:
                        logger.exception("processing failed")
                        raise
                self.assertIn(b"ValueError: original \\u96ea", data.getvalue())
                self.assertIn("ValueError: original \u96ea", path.read_text(encoding="utf-8"))
