from __future__ import annotations

import json
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "controller"))
from delta import ChangedRange, apply_delta_bundle, build_bundle_from_raw


class DeltaSafetyTests(unittest.TestCase):
    """Exercise corruption refusal and interrupted writes against real raw files."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.target = self.root / "target.raw"
        self.payload = self.root / "delta.bin"
        self.metadata = self.root / "delta.json"
        self.original = b"A" * 32
        self.source = b"X" * 8 + b"A" * 8 + b"Y" * 8 + b"A" * 8
        self.target.write_bytes(self.original)
        self.meta = build_bundle_from_raw(
            BytesIO(self.source), [ChangedRange(0, 8), ChangedRange(16, 8)],
            self.payload, self.metadata, migration_id="m1", disk_id="disk0",
            virtual_size=32, sequence=1, reference_from="r0", reference_to="r1",
        )

    def apply(self):
        return apply_delta_bundle(self.metadata, self.payload, self.target)

    def save_metadata(self):
        self.metadata.write_text(json.dumps(self.meta))

    def refused_unchanged(self):
        self.save_metadata()
        with self.assertRaises((ValueError, OSError)):
            self.apply()
        self.assertEqual(self.target.read_bytes(), self.original)

    def test_bad_second_range_hash_refused_before_any_write(self):
        self.meta["ranges"][1]["sha256"] = "0" * 64
        self.refused_unchanged()

    def test_missing_hashes_refused(self):
        for key in ("payload_sha256", "range_sha256"):
            with self.subTest(key=key):
                if key == "payload_sha256":
                    saved = self.meta.pop(key)
                else:
                    saved = self.meta["ranges"][0].pop("sha256")
                self.refused_unchanged()
                if key == "payload_sha256":
                    self.meta[key] = saved
                else:
                    self.meta["ranges"][0]["sha256"] = saved

    def test_unsorted_metadata_preserves_payload_mapping(self):
        self.meta["ranges"].reverse()
        self.save_metadata()
        self.assertTrue(self.apply()["destination_verified"])
        self.assertEqual(self.target.read_bytes(), self.source)

    def test_invalid_second_range_refused_before_any_write(self):
        for key, value in (("offset", -1), ("offset", 30), ("offset", 4),
                           ("payload_offset", -1), ("payload_offset", 100),
                           ("payload_offset", 0), ("length", 0), ("length", 1.5)):
            with self.subTest(key=key, value=value):
                saved = self.meta["ranges"][1][key]
                self.meta["ranges"][1][key] = value
                self.refused_unchanged()
                self.meta["ranges"][1][key] = saved

    def test_truncated_payload_refused_before_any_write(self):
        self.payload.write_bytes(self.payload.read_bytes()[:-1])
        self.refused_unchanged()

    def test_undersized_target_is_not_extended(self):
        self.target.write_bytes(b"A" * 24)
        with self.assertRaisesRegex(ValueError, "target is smaller"):
            self.apply()
        self.assertEqual(self.target.read_bytes(), b"A" * 24)

    def test_short_writes_are_completed(self):
        real_write = os.pwrite
        with patch("delta.os.pwrite", side_effect=lambda fd, data, offset: real_write(fd, data[:3], offset)):
            result = self.apply()
        self.assertEqual(result["bytes_written"], 16)
        self.assertEqual(self.target.read_bytes(), self.source)

    def test_zero_progress_write_fails(self):
        with patch("delta.os.pwrite", return_value=0):
            with self.assertRaisesRegex(OSError, "no progress"):
                self.apply()
        self.assertEqual(self.target.read_bytes(), self.original)

    def test_interrupted_bundle_can_be_replayed(self):
        real_write = os.pwrite
        calls = 0
        def interrupted(fd, data, offset):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("injected disk failure")
            return real_write(fd, data, offset)
        with patch("delta.os.pwrite", side_effect=interrupted):
            with self.assertRaisesRegex(OSError, "injected"):
                self.apply()
        self.assertNotEqual(self.target.read_bytes(), self.original)
        self.assertTrue(self.apply()["destination_verified"])
        self.assertEqual(self.target.read_bytes(), self.source)

    def test_readback_failure_is_not_success(self):
        with patch("delta.os.pread", return_value=b"Z" * 8):
            with self.assertRaisesRegex(OSError, "readback checksum"):
                self.apply()

    def test_fsync_failure_is_not_success(self):
        with patch("delta.os.fsync", side_effect=OSError("injected flush failure")):
            with self.assertRaisesRegex(OSError, "flush failure"):
                self.apply()

    def test_empty_delta_verified(self):
        build_bundle_from_raw(BytesIO(self.source), [], self.payload, self.metadata,
                              migration_id="m1", disk_id="disk0", virtual_size=32,
                              sequence=1, reference_from="r0", reference_to="r1")
        self.assertEqual(self.apply()["bytes_written"], 0)
        self.assertEqual(self.target.read_bytes(), self.original)

    def test_remote_entrypoint_uses_shared_validation(self):
        controller = Path(__file__).resolve().parents[1] / "controller"
        for name in ("remote_apply_delta.py", "delta.py"):
            shutil.copyfile(controller / name, self.root / name)
        command = [sys.executable, str(self.root / "remote_apply_delta.py"),
                   "--metadata", str(self.metadata), "--payload", str(self.payload),
                   "--target", str(self.target)]
        self.meta["ranges"][1]["sha256"] = "0" * 64
        self.save_metadata()
        failed = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(failed.returncode, 2, failed.stderr)
        self.assertEqual(self.target.read_bytes(), self.original)
        self.meta["ranges"][1]["sha256"] = hashlib.sha256(b"Y" * 8).hexdigest()
        self.save_metadata()
        passed = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(passed.returncode, 0, passed.stderr)
        self.assertTrue(json.loads(passed.stdout)["destination_verified"])
        self.assertEqual(self.target.read_bytes(), self.source)
