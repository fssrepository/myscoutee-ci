"""Run the actual GitHub routing and release steps against local fixtures."""
from hashlib import sha256
import os
import json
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
                self.assertEqual(env.get('MYSCOUTEE_PARTIAL_SERVICES'), 'server' if delivery == 'partial' else None)
                self.assertEqual(env['MYSCOUTEE_COMPATIBLE_PACKAGE_VERSIONS'], version[:-1] + '0')
                self.assertEqual(env.get('LAB_PARTIAL_SERVICES', 'server'),
                                 'server,nginx' if delivery == 'deb' else 'server')

    def test_patch_packages_only_the_declared_migration_and_checks_its_payload(self):
        step = next(s for s in JOBS['publish']['steps'] if 'package-partial-release-data' in s.get('run', ''))
        self.assertEqual(step['if'], "env.DELIVERY == 'partial'")
        config = self.root / 'config/packaging'
        (config / 'release').mkdir(parents=True)
        settings = config / 'release/settings.json'
        settings.write_text('{"partialData":{"requiredMigration":"1.6.2/migrate.js"}}')
        dist = self.root / 'dist'
        dist.mkdir()
        stub = self.root / 'npm'
        stub.write_text("""#!/bin/bash
set -eu
test "$*" = "--prefix config/packaging run release -- package-partial-release-data $RUNNER_TEMP/partial-data"
mkdir "$7"
cd "$7"
echo data > payload
sha256sum payload > SHA256SUMS
if [[ "$CORRUPT" == yes ]]; then echo changed >> payload; fi
""")
        stub.chmod(0o700)
        def package(version, corrupt='no'):
            work = Path(tempfile.mkdtemp(dir=self.root))
            env = dict(self.env, FRONTEND=str(self.root), RUNNER_TEMP=str(work), MYSCOUTEE_DIST_DIR=str(dist), CORRUPT=corrupt,
                       MYSCOUTEE_VERSION=version, PATH=str(self.root) + os.pathsep + os.environ['PATH'])
            return subprocess.run(['bash', '-ec', step['run']], cwd=self.root, env=env, capture_output=True)
        self.assertEqual(package('1.6.3').returncode, 0)
        self.assertNotEqual(package('1.6.2').returncode, 0)
        migration = config / 'migrations/1.6.2/migrate.js'
        migration.parent.mkdir(parents=True)
        migration.touch()
        self.assertNotEqual(package('1.6.2', 'yes').returncode, 0)
        self.assertEqual(list(dist.iterdir()), [])
        result = package('1.6.2')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(list(dist.iterdir()), [])
        builds = [s for s in JOBS['publish']['steps'] if 'project.deb()' in s.get('run','')]
        self.assertEqual(len(builds), 1)
        self.assertNotIn('if', builds[0])

    def test_project_owns_release_title_and_notes(self):
        step = next(s for s in JOBS['publish']['steps'] if s.get('id') == 'metadata')
        (self.root/'.lab').mkdir()
        (self.root/'.lab/library').symlink_to(ROOT)
        (self.root/'config/ci').mkdir(parents=True)
        for name, folder in [('MyScoutee', 'guides/development/releases'), ('MyScoutee Template', 'guides/releases')]:
            (self.root/folder).mkdir(parents=True)
            (self.root/folder/'v1.6.2.md').write_text(name)
            (self.root/'config/ci/project.json').write_text(json.dumps({
                'release_name': name, 'release_notes': folder+'/v{version}.md'}))
            (self.root/'output').write_text('')
            subprocess.run(['bash','-ec',step['run']], cwd=self.root, check=True,
                env=dict(self.env, MYSCOUTEE_VERSION='1.6.2', MYSCOUTEE_DIST_DIR=str(self.root)))
            self.assertEqual((self.root/'output').read_text(), 'title='+name+' 1.6.2\n')
            self.assertEqual((self.root/'release-notes.md').read_text(), name)

    def test_initial_web_and_mobile_release_uses_the_project_title(self):
        jobs = yaml.safe_load((ROOT/'.github/workflows/frontend.yml').read_text())['jobs']
        step = next(s for s in jobs['build']['steps'] if s.get('id') == 'metadata')
        publish = jobs['release']['steps'][-1]
        self.assertEqual(jobs['build']['outputs']['title'], '${{ steps.metadata.outputs.title }}')
        self.assertEqual(publish['env']['TITLE'], '${{ needs.build.outputs.title }}')
        (self.root/'.lab').mkdir()
        (self.root/'.lab/library').symlink_to(ROOT)
        (self.root/'config/ci').mkdir(parents=True)
        spec = self.root/'config/ci/project.json'
        stub = self.root/'gh'
        stub.write_text("""#!/bin/bash
case "$1 $2" in
  'api repos/example/product/commits/v1.6.2') echo original ;;
  'release view') exit 1 ;;
  'release create') printf '%s\\n' "$@" > published ;;
  *) exit 2 ;;
esac
""")
        stub.chmod(0o700)
        env = dict(self.env, MYSCOUTEE_VERSION='1.6.2', GITHUB_REF_NAME='v1.6.2',
                   REVISION='original', PATH=str(self.root)+os.pathsep+os.environ['PATH'])
        for name in ['MyScoutee Template', 'MyScoutee Frontend']:
            spec.write_text(json.dumps({'project': 'example', 'release_name': name}))
            (self.root/'output').write_text('')
            subprocess.run(['bash','-ec',step['run']], cwd=self.root, env=env, check=True)
            title = (self.root/'output').read_text().strip().removeprefix('title=')
            subprocess.run(['bash','-ec',publish['run']], cwd=self.root, env=dict(env,TITLE=title), check=True)
            args = (self.root/'published').read_text().splitlines()
            self.assertEqual(args[args.index('--title')+1], name+' 1.6.2')
        spec.write_text(json.dumps({'release_name': 'Product\nother=value'}))
        invalid = subprocess.run(['bash','-ec',step['run']], cwd=self.root, env=env, capture_output=True)
        self.assertNotEqual(invalid.returncode, 0)

    def test_only_the_verified_pair_is_published_for_an_unchanged_tag(self):
        job = JOBS['release-deb']
        self.assertNotIn('if', job)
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
  'release edit') echo "$*" > ../edited ;;
  'release upload'|'release create') echo "$*" > ../published ;;
  *) exit 2 ;;
esac
""")
        stub.chmod(0o700)
        def publish(current='original', exists='true'):
            env = dict(self.env, VERSION='1.6.0', TITLE='Product 1.6.0', REVISION='original', CURRENT=current, EXISTS=exists,
                       PATH=str(self.root) + os.pathsep + os.environ['PATH'])
            return subprocess.run(['bash', '-ec', step['run']], cwd=self.root, env=env, capture_output=True)
        receipt = self.root / 'published'
        for exists, command in [('true', 'upload'), ('false', 'create')]:
            self.assertEqual(publish(exists=exists).returncode, 0)
            args = receipt.read_text().split()
            self.assertEqual(args[:3], ['release', command, 'v1.6.0'])
            self.assertEqual(args[-2:], [file.name, checksum.name])
            self.assertNotIn('--clobber', args)
            metadata = receipt if command == 'create' else self.root/'edited'
            self.assertIn('--title Product 1.6.0', metadata.read_text())
            if command == 'create':
                self.assertIn('--verify-tag', args)
                self.assertIn('--generate-notes', args)
            receipt.unlink()
        (dist/'release-notes.md').write_text('Tagged release notes')
        self.assertEqual(publish(exists='false').returncode, 0)
        self.assertIn('--notes-file release-notes.md', receipt.read_text())
        receipt.unlink()
        self.assertNotEqual(publish(current='moved').returncode, 0)
        file.write_bytes(b'changed')
        self.assertNotEqual(publish().returncode, 0)
        self.assertFalse(receipt.exists())
