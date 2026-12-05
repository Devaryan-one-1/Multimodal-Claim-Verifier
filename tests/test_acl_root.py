"""A release must reject both an ACL payload and a consumer even after renaming."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from deploy.check_acl_root import verify


class AclRootTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('cc') and shutil.which('readelf'), 'ELF build tools required')
    def test_payload_and_consumer_are_detected_by_dynamic_metadata(self):
        with tempfile.TemporaryDirectory() as folder:
            src = Path(folder)
            image = src / 'root'
            image.mkdir()
            lib = src / 'unrelated-name.so'
            subprocess.run(['cc', '-shared', '-fPIC', '-Wl,-soname,libacl.so.1', '-x', 'c',
                            '-', '-o', str(lib)], input=b'int fixture(void) {return 0;}\n', check=True)
            renamed = image / 'renamed.so'
            shutil.copy(lib, renamed)
            with self.assertRaisesRegex(ValueError, 'ELF payload or dependency'):
                verify(image)
            renamed.unlink()
            consumer = image / 'consumer'
            subprocess.run(['cc', '-x', 'c', '-', '-x', 'none', str(lib), '-o', str(consumer)],
                           input=b'extern int fixture(void); int main(void){return fixture();}\n', check=True)
            with self.assertRaisesRegex(ValueError, 'ELF payload or dependency'):
                verify(image)
            consumer.unlink()
            shutil.copy(sys.executable, image / 'python')
            self.assertEqual(verify(image), 1)
            (image / 'libacl.so.1').symlink_to('missing')
            with self.assertRaisesRegex(ValueError, 'ACL library name'):
                verify(image)
