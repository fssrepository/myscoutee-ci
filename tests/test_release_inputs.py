import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import release_inputs as inputs


class ReleaseInputs(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.revision = 'a' * 40
        self.version = '1.6.0'

    def plan(self, project):
        with patch.object(inputs, 'stage') as stage, patch.object(inputs, 'read', return_value=self.revision), \
                patch.object(Path, 'read_text', return_value=json.dumps(project)), \
                patch('sys.argv', ['release_inputs.py', self.version, 'owner/product', 'frontend/angular', 'go']):
            inputs.main()
        return [(call.args[0], call.args[1]) for call in stage.call_args_list]

    def test_external_owners(self):
        self.assertEqual(self.plan(dict(project='product', frontend='web', server='api')),
                         [('frontend', 'owner/web'), ('server', 'owner/api')])

    def test_embedded_product_uses_own_web_and_builds_local_server(self):
        self.assertEqual(self.plan(dict(project='product')), [('frontend', 'owner/product')])

    def test_moved_dependency_tag(self):
        with patch.object(inputs, 'read', side_effect=[self.revision, '160000 commit ' + 'b'*40 + ' frontend']):
            with self.assertRaisesRegex(ValueError, 'does not match'):
                inputs.owner_revision('owner/web', self.version, 'frontend')

    def test_reject_changed_bytes_and_mixed_web_builds(self):
        for kind, file in [('frontend','frontend-1.6.0-web.tar.gz'), ('server','server-1.6.0-go-linux-amd64')]:
            data = self.root / file
            data.write_bytes(b'checked')
            digest = hashlib.sha256(data.read_bytes()).hexdigest()
            record = dict(version=self.version, revision=self.revision, file=file, sha256=digest)
            if kind == 'frontend':
                record = dict(version=self.version, revision=self.revision,
                              packages=[dict(record, target='web', web=digest)])
            manifest = self.root / 'manifest.json'
            manifest.write_text(json.dumps(record))
            def verify():
                return inputs.verify(self.root, manifest.name, self.version, self.revision, kind)
            self.assertEqual(verify(), data)
            data.write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'release bytes'):
                verify()
            if kind == 'frontend':
                record['packages'][0]['web'] = 'mismatch'
                manifest.write_text(json.dumps(record))
                with self.assertRaisesRegex(ValueError, 'same build'):
                    verify()
