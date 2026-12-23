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
                subprocess.run(['bash', script, app, base], check=True,
                               env=dict(os.environ, GOPROXY='off', GOTOOLCHAIN='local'))
                binaries.append((app / 'build/libs/server').read_bytes())
                self.assertEqual((app / 'go.mod').read_text(), mod)
                self.assertFalse((app / 'go.work').exists())
                self.assertNotIn(os.fsencode(root), binaries[-1])
            self.assertTrue(binaries[0] == binaries[1], 'Release depends on the checkout path')
