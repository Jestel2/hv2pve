from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'controller'))
from state import migration_lock


class MigrationLockTests(unittest.TestCase):
    def test_concurrent_operation_rejected_and_exception_releases_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'state.json'
            with self.assertRaisesRegex(ValueError,'operation failed'):
                with migration_lock(path):
                    with self.assertRaisesRegex(RuntimeError,'owns this migration'):
                        with migration_lock(path):
                            self.fail('duplicate operation entered')
                    raise ValueError('operation failed')
            with migration_lock(path):
                pass

    def test_symlink_lock_is_not_followed(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'state.json'
            target=Path(directory)/'other'
            target.write_text('preserve')
            Path(str(path)+'.lock').symlink_to(target)
            with self.assertRaises(OSError):
                with migration_lock(path):
                    self.fail('symlink followed')
            self.assertEqual(target.read_text(),'preserve')
