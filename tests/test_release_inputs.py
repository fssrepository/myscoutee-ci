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

    def plan(self, project, *args):
        with patch.object(inputs, 'stage') as stage, patch.object(inputs, 'read', return_value=self.revision), \
                patch.object(Path, 'read_text', return_value=json.dumps(project)), \
                patch('sys.argv', ['release_inputs.py', self.version, 'owner/product', 'frontend/angular', 'go', *args]):
            inputs.main()
        return [(call.args[0], call.args[1]) for call in stage.call_args_list]

    def test_external_owners(self):
        self.assertEqual(self.plan(dict(project='product', frontend='web', server='api')),
                         [('frontend', 'owner/web'), ('server', 'owner/api')])

    def test_embedded_product_uses_own_web_and_builds_local_server(self):
        self.assertEqual(self.plan(dict(project='product')), [('frontend', 'owner/product')])

    def test_server_patch_skips_external_and_embedded_web_releases(self):
        for web in ({}, {'frontend': 'web'}):
            spec = dict(project='product', **web)
            self.assertEqual(self.plan(spec, '--services', 'server'), [])
            self.assertEqual(self.plan(dict(spec, server='api'), '--services', 'server'),
                             [('server', 'owner/api')])

    def test_server_image_skips_web_and_binary(self):
        for candidate in (False, True):
            with patch.object(inputs, 'stage') as stage, patch.object(inputs, 'stage_server_image') as image, \
                    patch.object(inputs, 'read', return_value=self.revision):
                spec = dict(project='app', frontend='web', server='api')
                selected = inputs.stage_inputs(spec, 'org', self.version, self.root, 'go', candidate=candidate,
                                               server_only=True, server_image=self.root / 'images.json')
                self.assertEqual(selected, {'server': self.revision})
                stage.assert_not_called()
                image.assert_called_once_with('org/api', self.version, self.revision, self.root / 'images.json')

    def test_reject_mixed_owner_inventory(self):
        repo = 'ghcr.io/org/api'
        image = dict(service='server', reference=f'{repo}:{self.version}-go-prod',
                     digest=repo+'@sha256:'+'1'*64, imageId='sha256:'+'2'*64)
        record = dict(version=self.version, revision=self.revision, images=[image])
        def verify(data):
            inputs.verify_server_image(data, 'org/api', self.version, self.revision)
        verify(record)
        for bad in (dict(revision='b'*40), dict(version='0.1.0'), dict(images=[image, image]),
                    dict(images=[dict(image, service='nginx')]), dict(images=[dict(image, reference=repo+':latest')]),
                    dict(images=[dict(image, digest='ghcr.io/org/other@sha256:'+'1'*64)])):
            with self.assertRaises(ValueError):
                verify(dict(record, **bad))

    def test_only_server_external(self):
        self.assertEqual(self.plan(dict(project='product', server='new-api')),
                         [('frontend', 'owner/product'), ('server', 'owner/new-api')])

    def test_only_frontend_external(self):
        self.assertEqual(self.plan(dict(project='product', frontend='new-web')), [('frontend','owner/new-web')])

    def test_candidate_uses_the_same_owners_without_gitlinks(self):
        for web in (True, False):
            for api in (True, False):
                spec = dict(project='product')
                if web: spec['frontend']='new-web'
                if api: spec['server']='new-api'
                with patch.object(inputs,'stage') as stage, patch.object(inputs,'read',return_value=self.revision):
                    selected=inputs.stage_inputs(spec,'owner',self.version,Path('frontend/angular'),'go',candidate=True)
                self.assertEqual(set(selected), set(spec)-{'project'})
                self.assertEqual(stage.call_count,len(selected))

    def test_existing_broken_owner_cannot_be_substituted(self):
        with patch.object(inputs,'read',return_value=self.revision), patch.object(inputs,'stage',side_effect=ValueError('broken')):
            with self.assertRaisesRegex(ValueError, 'broken'):
                inputs.stage_inputs(dict(project='app',server='owner'),'org',self.version,self.root,'go',candidate=True)

    def test_no_local_source_and_no_release(self):
        with patch.object(inputs,'read',return_value=''), self.assertRaisesRegex(ValueError, 'local preview'):
            inputs.stage_inputs(dict(project='app',frontend='web'),'org',self.version,self.root,'go',candidate=True)

    def test_owner_identity_is_checked_without_submodule(self):
        with patch.object(inputs, 'read', return_value=self.revision), patch.dict(inputs.os.environ, {
                'LAB_UPSTREAM_PROJECT':'api','LAB_UPSTREAM_VERSION':self.version,'LAB_UPSTREAM_REVISION':'b'*40}):
            with self.assertRaisesRegex(ValueError, 'downstream trigger'):
                inputs.stage_inputs(dict(project='product',server='api'),'org',self.version,self.root,'go',candidate=True)

    def test_moved_dependency_tag(self):
        with patch.object(inputs, 'read', side_effect=[self.revision, '160000 ' + 'b'*40 + ' 0 frontend']):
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
