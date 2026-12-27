"""Check the real release script with local, offline Go modules."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


@unittest.skipUnless(shutil.which('go'), 'Go toolchain required')
class GoServerBuild(unittest.TestCase):
    def test_release_binary_is_independent_of_checkout_paths(self):
        script = Path(__file__).resolve().parents[1] / 'scripts/go-server.sh'
        with tempfile.TemporaryDirectory() as work:
            binaries = []
            for layout in ('checkout', 'nested/second-checkout'):
                root = Path(work) / layout
                base, app = root / 'base', root / 'app'
                base.mkdir(parents=True)
                app.mkdir()
                module = 'github.com/fssrepository/myscoutee-base/server/go'
                (base / 'go.mod').write_text(f'module {module}\n\ngo 1.22\n')
                (base / 'base.go').write_text('package base\nconst Value = 1\n')
                def git(*args):
                    subprocess.run(['git', *args], cwd=base, check=True)
                git('init', '-q')
                git('add', '.')
                git('-c', 'user.name=Test', '-c', 'user.email=test@example.com', 'commit', '-qm', 'Base')
                git('tag', 'v1.6.0')
                mod = (f'module example.com/server\n\ngo 1.22\nrequire (\n {module} v1.6.0-go\n)\n'
                       f'replace {module} => ../../development-only\n')
                (app / 'go.mod').write_text(mod)
                (app / 'go.sum').touch()
                (app / 'main.go').write_text(f'package main\nimport base "{module}"\nfunc main() {{ println(base.Value) }}\n')
                (app / 'integration_test.go').write_text(
                    '//go:build integration\n\npackage main\nimport ("os"; "testing")\n'
                    'func TestServices(t *testing.T) {\n'
                    ' if os.Getenv("MYSCOUTEE_TEST_MONGO_PORT") != "1234" || '
                    'os.Getenv("MYSCOUTEE_TEST_REDIS_PORT") != "5678" { t.Fatal("wrong services") }\n'
                    ' if err := os.WriteFile("integration.ran", nil, 0600); err != nil { t.Fatal(err) }\n}\n')
                env = dict(os.environ, GOPROXY='off', GOTOOLCHAIN='local')
                env.pop('MYSCOUTEE_TEST_MONGO_PORT', None)
                env.pop('MYSCOUTEE_TEST_REDIS_PORT', None)
                subprocess.run(['bash', script, '--test', app, base], check=True, env=env)
                self.assertFalse((app / 'build/libs/server').exists())
                services = layout == 'checkout'
                if services:
                    env.update(MYSCOUTEE_TEST_MONGO_PORT='1234', MYSCOUTEE_TEST_REDIS_PORT='5678')
                    subprocess.run(['bash', script, '--coverage', app, base], check=True, env=env)
                    for report in ('tests.json', 'coverage.out', 'branches.xml'):
                        self.assertTrue((app / 'build/sonar' / report).is_file())
                    self.assertFalse((app / 'integration.ran').exists())
                    self.assertFalse((app / 'build/libs/server').exists())
                subprocess.run(['bash', script, app, base], check=True, env=env)
                self.assertEqual((app / 'integration.ran').exists(), services)
                binaries.append((app / 'build/libs/server').read_bytes())
                self.assertEqual((app / 'go.mod').read_text(), mod)
                self.assertFalse((app / 'go.work').exists())
                self.assertNotIn(os.fsencode(root), binaries[-1])
            self.assertTrue(binaries[0] == binaries[1], 'Release depends on the checkout path')
