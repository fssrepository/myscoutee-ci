"""Run the actual GitHub routing and release steps against local fixtures."""
from hashlib import sha256
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
JOBS = yaml.safe_load((ROOT / '.github/workflows/partial.yml').read_text())['jobs']


class ApplicationWorkflow(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = dict(os.environ, GITHUB_ENV=str(self.root / 'env'), GITHUB_OUTPUT=str(self.root / 'output'),
                        GITHUB_REPOSITORY='example/product', LAB_PARTIAL_SERVICES='server')

    def test_tag_selects_the_same_base_for_the_package_and_subsequent_patch(self):
        def git(*args):
            return subprocess.check_output(['git', *args], cwd=self.root, text=True, stderr=subprocess.PIPE).strip()
        git('init', '-q')
        git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'fixture', '--allow-empty')
        git('remote', 'add', 'origin', '.')
        (self.root / '.lab').mkdir()
        (self.root / '.lab/library').symlink_to(ROOT)
        source = next(step for step in JOBS['publish']['steps'] if step.get('id') == 'source')
        for version, delivery in [('1.6.0', 'deb'), ('1.6.1', 'partial'), ('1.6.2', 'partial'), ('2.0.0', 'deb')]:
            with self.subTest(version=version):
                git('tag', 'v' + version)
                for name in ('env', 'output'):
                    (self.root / name).write_text('')
                revision = git('rev-parse', 'HEAD')
                subprocess.run(['bash', '-ec', source['run']], cwd=self.root, check=True, capture_output=True,
                               env=dict(self.env, GITHUB_SHA=revision, MYSCOUTEE_VERSION=version))
                env = dict(row.split('=', 1) for row in (self.root / 'env').read_text().splitlines())
                output = dict(row.split('=', 1) for row in (self.root / 'output').read_text().splitlines())
                self.assertEqual(output, {'revision': revision, 'delivery': delivery})
                self.assertEqual(env['DELIVERY'], delivery)
                self.assertEqual(env['MYSCOUTEE_COMPATIBLE_PACKAGE_VERSIONS'], version[:-1] + '0')
                self.assertEqual(env.get('LAB_PARTIAL_SERVICES', 'server'),
                                 'server,nginx' if delivery == 'deb' else 'server')

    def test_only_the_verified_pair_is_published_for_an_unchanged_tag(self):
        job = JOBS['release-deb']
        self.assertEqual(job['if'], "needs.publish.outputs.delivery == 'deb'")
        self.assertEqual(job['permissions'], {'contents': 'write'})
        step = job['steps'][-1]
        dist = self.root / 'dist'
        dist.mkdir()
        file = dist / 'myscoutee_1.6.0-rust_amd64.deb'
        file.write_bytes(b'deb')
        checksum = file.with_suffix('.deb.sha256')
        checksum.write_text(f'{sha256(file.read_bytes()).hexdigest()}  {file.name}\n')
        stub = self.root / 'gh'
        stub.write_text("""#!/bin/bash
case "$1 $2" in
  'api repos/example/product/git/ref/tags/v1.6.0') echo "$CURRENT" ;;
  'release view') test "$EXISTS" = true ;;
  'release upload'|'release create') echo "$*" > ../published ;;
  *) exit 2 ;;
esac
""")
        stub.chmod(0o700)
        def publish(current='original', exists='true'):
            env = dict(self.env, VERSION='1.6.0', REVISION='original', CURRENT=current, EXISTS=exists,
                       PATH=str(self.root) + os.pathsep + os.environ['PATH'])
            return subprocess.run(['bash', '-ec', step['run']], cwd=self.root, env=env, capture_output=True)
        receipt = self.root / 'published'
        for exists, command in [('true', 'upload'), ('false', 'create')]:
            self.assertEqual(publish(exists=exists).returncode, 0)
            args = receipt.read_text().split()
            self.assertEqual(args[:3], ['release', command, 'v1.6.0'])
            self.assertEqual(args[-2:], [file.name, checksum.name])
            self.assertNotIn('--clobber', args)
            if command == 'create':
                self.assertIn('--verify-tag', args)
            receipt.unlink()
        self.assertNotEqual(publish(current='moved').returncode, 0)
        file.write_bytes(b'changed')
        self.assertNotEqual(publish().returncode, 0)
        self.assertFalse(receipt.exists())
