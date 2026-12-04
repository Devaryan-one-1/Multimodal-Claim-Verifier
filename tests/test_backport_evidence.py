"""Byte/provenance checks, including error conditions that must fail closed."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from deploy import backport_evidence as evidence
from deploy.runtime_inventory import presence_info


class BackportEvidenceTests(unittest.TestCase):
    def test_inspection_verifies_bytes_and_rejects_modified_library(self):
        with tempfile.TemporaryDirectory() as directory:
            path = '/usr/lib/x86_64-linux-gnu/libmount.so.1.1.0'
            expected = hashlib.sha256(b'reviewed library').hexdigest()
            (Path(directory) / 'util-linux.json').write_text(json.dumps({'payload_sha256': {path: expected}}))
            with patch.object(evidence, 'digest', return_value=expected):
                self.assertEqual(evidence.inspect('util-linux', directory)['payload_matches'], {path: True})
            with patch.object(evidence, 'digest', return_value='0' * 64):
                self.assertEqual(evidence.inspect('util-linux', directory)['payload_matches'], {path: False})

    def test_manifest_cannot_read_unrelated_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            for path in ('/etc/shadow', '/usr/lib/x86_64-linux-gnu/../../etc/shadow'):
                (Path(directory) / 'util-linux.json').write_text(json.dumps({'payload_sha256': {path: 'a' * 64}}))
                with patch.object(evidence, 'digest') as digest:
                    self.assertEqual(evidence.inspect('util-linux', directory)['error_type'], 'ValueError')
                    digest.assert_not_called()

    def test_missing_manifest_is_not_a_successful_verification(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(evidence.inspect('sqlite3', directory)['error_type'], 'FileNotFoundError')

    def test_broken_symlink_and_permission_denial_do_not_count_as_absent(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'infocmp'
            self.assertEqual(presence_info(path), {'present': False})
            path.symlink_to(Path(directory) / 'missing')
            self.assertEqual(presence_info(path), {'present': True})
        with patch.object(Path, 'lstat', side_effect=PermissionError('private diagnostic')):
            self.assertEqual(presence_info('/usr/bin/infocmp'), {'error_type': 'PermissionError'})

    def test_capture_uses_package_source_version_and_fails_on_inconsistent_exports(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'libmount1.deb').touch()
            (root / 'build.sh').write_text('reviewed builder')
            (root / 'fix.patch').write_text('reviewed fix')
            (root / 'payload.sha256').write_text('a' * 64 + '  usr/lib/x86_64-linux-gnu/libmount.so.1.1.0\n')
            fields = {'Package': 'libmount1', 'Version': '2.41.5-0+deb13u1+verifier1',
                      'Source': 'util-linux (2.41.5-0+deb13u1+verifier1)', 'Architecture': 'amd64'}
            with patch.object(evidence.subprocess, 'check_output', side_effect=lambda args, **kw: fields[args[-1]]):
                evidence.capture('util-linux', root/'build.sh', root, root/'payload.sha256', root/'out.json')
                manifest = json.loads((root/'out.json').read_text())
                self.assertEqual(manifest['source_version'], fields['Version'])
                self.assertEqual(manifest['patches']['fix.patch'], hashlib.sha256(b'reviewed fix').hexdigest())
                fields.update(Package='util-linux', Source='')
                evidence.capture('util-linux', root/'build.sh', root, root/'payload.sha256', root/'out.json')
                manifest = json.loads((root/'out.json').read_text())
                self.assertEqual(manifest['source_version'], fields['Version'])
                self.assertEqual(manifest['packages'], {'util-linux': fields['Version']})
                fields['Package'] = 'libmount1'
                with self.assertRaises(ValueError):
                    evidence.capture('util-linux', root/'build.sh', root, root/'payload.sha256', root/'out.json')
                fields['Source'] = 'unexpected'
                with self.assertRaises(ValueError):
                    evidence.capture('util-linux', root/'build.sh', root, root/'payload.sha256', root/'out.json')


if __name__ == '__main__':
    unittest.main()
