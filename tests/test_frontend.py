"""The release flag validates versions. Only ANDROID_SIGN controls signing."""
import base64
import io
import json
import sys
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from scripts import frontend as app

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))


class FrontendTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        for mock in (patch.multiple(app, ROOT=root, MOBILE=root / 'mobile', WEB=root / 'angular',
                                    OUTPUT=root / 'build/distribution', STAGE=root / 'build/frontend'),
                     patch.dict(os.environ, {'MYSCOUTEE_VERSION': '1.6.0'}, clear=True)):
            mock.start()
            self.addCleanup(mock.stop)
        app.STAGE.mkdir(parents=True)
        app.WEB.mkdir()
        (app.MOBILE / 'android/app').mkdir(parents=True)
        (app.WEB / 'index.html').write_bytes(b'test')
        with tarfile.open(app.STAGE / 'web.tar.gz', 'w:gz') as archive:
            archive.add(app.WEB / 'index.html', 'index.html')

    def stage(self, stage, publish=True):
        args = ['frontend.py', stage] + (['--publish'] if publish else [])
        with patch('sys.argv', args), patch.object(app, 'command', return_value='revision') as run:
            app.main()
            return run

    def test_framework_default_and_invalid_directory(self):
        for value, expected in [('', 'angular'), ('angular', 'angular'), ('react', 'react')]:
            with patch.dict(os.environ, FRONTEND_FRAMEWORK=value):
                self.assertEqual(app.framework(), expected)
        with patch.dict(os.environ, FRONTEND_FRAMEWORK='../mobile'), self.assertRaises(ValueError):
            app.framework()

    def test_unavailable_framework_does_not_build_angular(self):
        with patch.object(app, 'WEB', app.ROOT / 'react'), patch.object(app, 'command') as run:
            with self.assertRaisesRegex(ValueError, 'Missing frontend/react'):
                app.web('1.6.0', False, False)
            run.assert_not_called()

    def test_react_uses_its_own_lock_without_components(self):
        react = app.ROOT / 'react'
        react.mkdir()
        (react / 'package-lock.json').write_text(json.dumps({'packages': {}}))
        (react / 'prod').mkdir()
        (react / 'prod/app-version.json').write_text('{"version":"1.6.0"}')
        with patch.object(app, 'WEB', react), patch.dict(os.environ, CI='true'), \
                patch.object(app, 'snapshot') as snapshot, patch.object(app, 'command') as run:
            app.web('1.6.0', True, False)
            snapshot.assert_called_once_with(True)
            run.assert_any_call('npm', 'run', 'build:prod', cwd=react)

    def test_release_without_keys_and_signed_qualification(self):
        for signed, suffix in [(False, '-unsigned'), (True, '')]:
            if signed:
                os.environ['ANDROID_SIGN'] = 'true'
            apk = app.MOBILE / f'android/app/build/outputs/apk/prod/release/app-prod-release{suffix}.apk'
            apk.parent.mkdir(exist_ok=True, parents=True)
            apk.write_bytes(b'checked by npm')
            self.stage('web', publish=not signed)
            run = self.stage('android', publish=not signed)
            run.assert_any_call('npm', 'run', 'android', '--', 'testProdDebugUnitTest', 'assembleProdRelease', cwd=app.MOBILE)
            self.assertEqual('--unsigned' in run.call_args.args, not signed)
            self.assertEqual(run.call_args.args[-1], apk)
            record = json.loads((app.ROOT / 'build/packages/android/package.json').read_text())
            self.assertEqual(record['file'], f'frontend-1.6.0-android{suffix}.apk')
        self.stage('collect', publish=False)
        self.assertEqual(len(list(app.OUTPUT.iterdir())), 3)

    def test_unsigned_registry_uses_the_tagged_bytes_and_checks_the_download(self):
        apk = app.MOBILE / 'android/app/build/outputs/apk/prod/release/app-prod-release-unsigned.apk'
        apk.parent.mkdir(parents=True)
        apk.write_bytes(b'checked payload')
        self.stage('web')
        self.stage('android')
        self.stage('collect')
        os.environ.update(GITHUB_REPOSITORY='owner/product', GITHUB_REF='refs/tags/v1.6.0',
                          GITHUB_ACTOR='actor', GH_TOKEN='fixture', FRONTEND_REVISION='revision')
        registry = {}

        def request(req, timeout):
            if req.get_method() == 'PUT':
                registry[req.full_url] = req.data
                return io.BytesIO()
            return io.BytesIO(registry[req.full_url])

        with patch('urllib.request.urlopen', side_effect=request):
            app.publish_unsigned_apk()
        prefix = ('https://maven.pkg.github.com/owner/product/com/raxim/myscoutee/'
                  'product-android-unsigned/1.6.0/product-android-unsigned-1.6.0')
        self.assertEqual(registry[prefix + '.apk'], apk.read_bytes())
        self.assertIn(b'<packaging>apk</packaging>', registry[prefix + '.pom'])
        with patch('urllib.request.urlopen', side_effect=[io.BytesIO(), io.BytesIO(b'changed')]):
            with self.assertRaisesRegex(ValueError, 'differs'):
                app.publish_unsigned_apk()
        with patch('urllib.request.urlopen') as publish:
            os.environ['GITHUB_REF'] = 'refs/heads/master'
            with self.assertRaisesRegex(ValueError, 'tag'):
                app.publish_unsigned_apk()
            os.environ['GITHUB_REF'] = 'refs/tags/v1.6.0'
            (app.OUTPUT / 'frontend-1.6.0-android-unsigned.apk').write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'verified'):
                app.publish_unsigned_apk()
            publish.assert_not_called()

    def test_unsigned_collect_checks_web_bytes_and_ignores_disabled_android(self):
        self.stage('web')
        with self.assertRaises(FileNotFoundError):
            self.stage('collect')
        os.environ['FRONTEND_ANDROID'] = 'false'
        self.stage('collect')
        self.assertEqual(len(list(app.OUTPUT.iterdir())), 2)
        (app.ROOT / 'build/packages/web/frontend-1.6.0-web.tar.gz').write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'hashes'):
            self.stage('collect')

    def test_disabled_signing_ignores_inputs_and_invalid_boolean_fails(self):
        os.environ['ANDROID_KEYSTORE_BASE64'] = 'not a key'
        with app.android_inputs(False):
            self.assertFalse((app.MOBILE / 'android/app/release.keystore').exists())
        os.environ['ANDROID_SIGN'] = 'yes'
        with self.assertRaisesRegex(ValueError, 'ANDROID_SIGN'):
            self.stage('build')

    def test_firebase_configuration_is_independent_of_signing(self):
        services = app.MOBILE / 'android/app/google-services.json'
        os.environ['ANDROID_GOOGLE_SERVICES_BASE64'] = base64.b64encode(b'{}').decode()
        os.environ['ANDROID_KEYSTORE_BASE64'] = 'ignored'
        with app.android_inputs(False):
            self.assertEqual(services.read_bytes(), b'{}')
            self.assertFalse((services.parent / 'release.keystore').exists())
        self.assertFalse(services.exists())

    def test_temporary_signing_inputs_are_private_and_cleaned_on_failure(self):
        key = app.MOBILE / 'android/app/release.keystore'
        os.environ['ANDROID_KEYSTORE_BASE64'] = base64.b64encode(b'test').decode()
        with self.assertRaisesRegex(RuntimeError, 'failed'), app.android_inputs(True):
            self.assertEqual(key.read_bytes(), b'test')
            self.assertEqual(key.stat().st_mode & 0o777, 0o600)
            raise RuntimeError('failed')
        self.assertFalse(key.exists())
        key.write_bytes(b'local')
        with self.assertRaises(FileExistsError), app.android_inputs(True):
            self.fail()
        self.assertEqual(key.read_bytes(), b'local')

    def test_reject_stale_web_build(self):
        app.prepare_web()
        app.prepare_web()
        (app.WEB / 'prod/index.html').write_bytes(b'old')
        with self.assertRaisesRegex(ValueError, 'differs'):
            app.prepare_web()
