import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import media.state as state


class TestAtomicConfigSaves(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.config_dir = self.tmp_dir / "config"
        self.maint_file = self.config_dir / "maintenance.json"
        self.ignored_file = self.config_dir / "ignored_channels.json"

    def tearDown(self):
        self._tmp.cleanup()

    def test_maintenance_and_ignored_channels_roundtrip(self):
        with patch.object(state, "CONFIG_DIR", self.config_dir), patch.object(
            state, "MAINTENANCE_FILE", self.maint_file
        ), patch.object(state, "IGNORED_CHANNELS_FILE", self.ignored_file):
            state.save_maintenance_state(True, "Upgrading")
            self.assertEqual(
                state.load_maintenance_state(),
                {"enabled": True, "reason": "Upgrading"},
            )
            state.save_maintenance_state(False, "")
            self.assertEqual(
                state.load_maintenance_state(),
                {"enabled": False, "reason": ""},
            )

            state.save_ignored_channels({300, 100, 200})
            self.assertEqual(state.load_ignored_channels(), {100, 200, 300})
            raw_list = json.loads(self.ignored_file.read_text(encoding="utf-8"))
            self.assertEqual(raw_list, [100, 200, 300])

    def test_interrupted_write_preserves_existing_config(self):
        with patch.object(state, "CONFIG_DIR", self.config_dir), patch.object(
            state, "MAINTENANCE_FILE", self.maint_file
        ), patch.object(state, "IGNORED_CHANNELS_FILE", self.ignored_file):
            state.save_maintenance_state(True, "Stable reason")
            state.save_ignored_channels({111, 222})

            with patch("media.state.os.replace", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    state.save_maintenance_state(False, "Corrupted")
                with self.assertRaises(OSError):
                    state.save_ignored_channels({999})

            # Existing valid configs remain intact and no temp files remain
            self.assertEqual(
                state.load_maintenance_state(),
                {"enabled": True, "reason": "Stable reason"},
            )
            self.assertEqual(state.load_ignored_channels(), {111, 222})
            leftover_tmps = list(self.config_dir.glob("*.tmp"))
            self.assertEqual(leftover_tmps, [])

    def test_partial_temp_write_exception_preserves_existing_config(self):
        with patch.object(state, "CONFIG_DIR", self.config_dir), patch.object(
            state, "MAINTENANCE_FILE", self.maint_file
        ):
            state.save_maintenance_state(True, "Initial valid")
            real_fdopen = os.fdopen

            class _PartialFailHandle:
                def __init__(self, real_handle):
                    self._real = real_handle

                def write(self, data):
                    self._real.write(data[:10])
                    self._real.flush()
                    raise OSError("simulated mid-write crash")

                def flush(self):
                    self._real.flush()

                def __enter__(self):
                    return self

                def __exit__(self, exc_type, exc, tb):
                    return self._real.__exit__(exc_type, exc, tb)

            with patch(
                "media.state.os.fdopen",
                side_effect=lambda fd, *a, **kw: _PartialFailHandle(real_fdopen(fd, *a, **kw)),
            ):
                with self.assertRaises(OSError):
                    state.save_maintenance_state(False, "Should not land")

            self.assertEqual(
                state.load_maintenance_state(),
                {"enabled": True, "reason": "Initial valid"},
            )
            self.assertEqual(list(self.config_dir.glob("*.tmp")), [])

    def test_cleanup_failure_does_not_mask_original_exception(self):
        with patch.object(state, "CONFIG_DIR", self.config_dir), patch.object(
            state, "MAINTENANCE_FILE", self.maint_file
        ):
            state.save_maintenance_state(True, "Keep me")
            with patch(
                "media.state.os.replace", side_effect=RuntimeError("replace failed")
            ), patch.object(Path, "unlink", side_effect=PermissionError("locked")):
                with self.assertRaisesRegex(RuntimeError, "replace failed"):
                    state.save_maintenance_state(False, "Overwrite")

            self.assertEqual(
                state.load_maintenance_state(),
                {"enabled": True, "reason": "Keep me"},
            )

    def test_successive_writes_use_unique_temp_filenames(self):
        seen_tmp_names: list[str] = []
        real_replace = os.replace

        def tracking_replace(src, dst):
            seen_tmp_names.append(Path(src).name)
            return real_replace(src, dst)

        with patch.object(state, "CONFIG_DIR", self.config_dir), patch.object(
            state, "MAINTENANCE_FILE", self.maint_file
        ), patch("media.state.os.replace", side_effect=tracking_replace):
            state.save_maintenance_state(True, "First")
            state.save_maintenance_state(False, "Second")
            state.save_maintenance_state(True, "Third")

        self.assertEqual(len(seen_tmp_names), 3)
        self.assertEqual(len(set(seen_tmp_names)), 3)

    def test_first_time_config_creation_creates_parent_and_file(self):
        fresh_dir = self.tmp_dir / "nested" / "config"
        fresh_maint = fresh_dir / "maintenance.json"
        self.assertFalse(fresh_dir.exists())
        with patch.object(state, "MAINTENANCE_FILE", fresh_maint):
            state.save_maintenance_state(True, "First boot")
            self.assertTrue(fresh_maint.exists())
            self.assertEqual(
                state.load_maintenance_state(),
                {"enabled": True, "reason": "First boot"},
            )
