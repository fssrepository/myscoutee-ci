"""Run the real Go coverage pipeline against a small, isolated module."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from xml.etree import ElementTree


@unittest.skipUnless(shutil.which('go'), 'Go toolchain required')
class GoCoverage(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory(prefix='branch test ')
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.runner = Path(__file__).resolve().parents[1] / 'scripts/go-coverage.sh'
        self.reports = self.root / 'build/sonar'
        (self.root / 'go.mod').write_text('module example.org/project\n\ngo 1.22\n')
        (self.root / 'other').mkdir()
        (self.root / 'main.go').write_text("""package example
type flag bool
func Check(ok flag, next func() bool) int {
    if bool(ok) && next() {
        return 2
    }
    return 0
}
func Choose(n int) {
    switch n {
    case 1:
    case 2:
    default:
    }
    for i := 0; i < n; i++ {}
    select {
    case <-make(chan bool):
    default:
    }
}
func NeverCalled(x bool) { if x {} }
""")
        (self.root / 'main_test.go').write_text("""package example
import "testing"
func TestShortCircuit(t *testing.T) {
    if Check(false, nil) != 0 {t.Fatal("unexpected")}
    Choose(1)
}
""")
        (self.root / 'other' / 'caller_test.go').write_text("""package other
import ("testing"; example "example.org/project")
func TestExternal(t *testing.T) {
    calls := 0
    if example.Check(true, func() bool {calls++;return true}) != 2 || calls != 1 {t.Fatal(calls)}
    example.Choose(1)
}
""")
        (self.root / 'excluded.go').write_text('//go:build integration\n\npackage example\nfunc OnlyIntegration(){if true {}}\n')

    def measure(self):
        return subprocess.run(['bash', self.runner], cwd=self.root, capture_output=True, text=True,
                              env=dict(os.environ, GOWORK='off', GOPROXY='off', GOTOOLCHAIN='local'))

    def test_outcomes_are_merged_across_packages_without_touching_sources(self):
        files = {f: f.read_bytes() for f in self.root.rglob('*.go')}
        result = self.measure()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(files, {f: f.read_bytes() for f in self.root.rglob('*.go')})
        self.assertFalse(list(self.reports.glob('.branches-*')))
        xml = ElementTree.parse(self.reports / 'branches.xml')
        self.assertEqual([f.get('path') for f in xml.findall('file')], ['main.go'])
        measured = {int(l.get('lineNumber')): (int(l.get('coveredBranches')), int(l.get('branchesToCover')))
                    for l in xml.findall('file/lineToCover')}
        self.assertEqual(measured, {4: (3, 4), 11: (1, 1), 12: (0, 1), 13: (0, 1),
                                    15: (2, 2), 17: (0, 1), 18: (1, 1), 21: (0, 2)})
        events = [json.loads(row) for row in (self.reports / 'tests.json').read_text().splitlines()]
        self.assertEqual(sum(e['Action'] == 'pass' and 'Test' in e for e in events), 2)
        profile = (self.reports / 'coverage.out').read_text().splitlines()
        self.assertEqual(profile[0], 'mode: set')
        self.assertEqual(len(profile[1:]), len({row.split()[0] for row in profile[1:]}))
        self.assertFalse(any('zz_msc' in row for row in profile))

    def test_test_failure_invalidates_previous_measurements(self):
        self.reports.mkdir(parents=True)
        for name in ('branches.xml', 'coverage.out'):
            (self.reports / name).write_text('previous')
        (self.root / 'main_test.go').write_text('package example\nimport "testing"\nfunc TestFail(t *testing.T){ t.Fatal("failed") }\n')
        result = self.measure()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('TestFail', result.stderr)
        self.assertFalse((self.reports / 'branches.xml').exists())
        self.assertFalse((self.reports / 'coverage.out').exists())
