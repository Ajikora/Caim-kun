"""Saving a setting must never cost the settings that were already saved."""

import errno
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from media import state

real_open = io.open


def full_disk(file, mode="r", *args, **kwargs):
    """Opens files as usual, but writing stops partway, as on a full disk."""
    handle = real_open(file, mode, *args, **kwargs)
    if "w" in mode:
        write = handle.write

        def fail(text):
            write(text[:20])
            raise OSError(errno.ENOSPC, "No space left on device")

        handle.write = fail
    return handle


class TestConfigSaves(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.config = Path(folder.name) / "config"
        for name, path in (
            ("CONFIG_DIR", self.config),
            ("MAINTENANCE_FILE", self.config / "maintenance.json"),
            ("IGNORED_CHANNELS_FILE", self.config / "ignored_channels.json"),
        ):
            patcher = patch.object(state, name, path)
            patcher.start()
            self.addCleanup(patcher.stop)
        # Also creates the missing config folder.
        state.save_ignored_channels({222, 111})
        state.save_maintenance_state(True, "Upgrading")

    def assert_settings_kept(self):
        self.assertEqual(state.load_ignored_channels(), {111, 222})
        self.assertEqual(
            state.load_maintenance_state(), {"enabled": True, "reason": "Upgrading"}
        )
        self.assertEqual(
            sorted(path.name for path in self.config.iterdir()),
            ["ignored_channels.json", "maintenance.json"],
        )

    def test_settings_can_be_saved_and_changed(self):
        self.assert_settings_kept()
        self.assertEqual(
            state.IGNORED_CHANNELS_FILE.read_text(encoding="utf-8"), "[\n  111,\n  222\n]"
        )
        self.assertEqual(
            state.MAINTENANCE_FILE.read_text(encoding="utf-8"),
            '{\n  "enabled": true,\n  "reason": "Upgrading"\n}',
        )
        state.save_ignored_channels(set())
        state.save_maintenance_state(False)
        self.assertEqual(state.load_ignored_channels(), set())
        self.assertEqual(state.load_maintenance_state(), {"enabled": False, "reason": ""})

    def test_full_disk_keeps_the_saved_settings(self):
        with patch("io.open", full_disk):
            with self.assertRaises(OSError):
                state.save_ignored_channels({333})
            with self.assertRaises(OSError):
                state.save_maintenance_state(False)
        self.assert_settings_kept()

    def test_file_in_use_keeps_the_saved_settings(self):
        # Windows refuses to replace a file that another program has open.
        with patch("os.replace", side_effect=PermissionError("in use")):
            with self.assertRaises(PermissionError):
                state.save_ignored_channels({333})
            with self.assertRaises(PermissionError):
                state.save_maintenance_state(False)
        self.assert_settings_kept()


if __name__ == "__main__":
    unittest.main()
