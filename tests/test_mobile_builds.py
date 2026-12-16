"""Partial mobile rollouts use only the selected product and store channels."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import mobile_builds


class MobileBuildTests(unittest.TestCase):
    def test_channels_merge_disable_and_repeat_without_a_rewrite(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / 'mobile-builds.properties'
            mobile_builds.publish(root, mobile_builds.parse(['apk=1', 'huawei=7', 'ios=4']))
            mobile_builds.publish(root, mobile_builds.parse(['apk=2', 'ios=0']))
            self.assertEqual(path.read_text(), 'apk=2\nhuawei=7\nios=0\n')
            inode = path.stat().st_ino
            mobile_builds.publish(root, {'apk': 2})
            self.assertEqual(inode, path.stat().st_ino)

    def test_invalid_input_fails_before_deployment(self):
        for value in ('', 'apk=1,apk=2', 'play=-1', 'ios=01', 'android=2', 'ios=2147483648',
                      'apk=1\nplay=2', 'huawei=2,', 'apk=1.5.1'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                mobile_builds.main('--check', value)

    def test_previous_file_survives_failed_replacement_and_symlinks_are_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / 'mobile-builds.properties'
            path.write_text('apk=1\n')
            with patch('os.replace', side_effect=OSError), self.assertRaises(OSError):
                mobile_builds.publish(root, {'apk': 2})
            self.assertEqual(list(root.iterdir()), [path])
            self.assertEqual(path.read_text(), 'apk=1\n')
            path.rename(root / 'other')
            path.symlink_to(root / 'other')
            with self.assertRaises(ValueError):
                mobile_builds.publish(root, {'apk': 2})
            self.assertEqual(path.read_text(), 'apk=1\n')

    def test_each_product_requires_its_own_read_only_mount(self):
        for package in ('myscoutee', 'myscoutee-template'):
            root = Path('/etc') / package / 'update'
            with patch.object(mobile_builds, 'publish') as publish, \
                    patch('subprocess.check_output', return_value=f'{root} false\n') as inspect:
                mobile_builds.main(package, 'apk=2')
                publish.assert_called_once_with(root, {'apk': 2})
                for invalid in (f'{root} true', '/etc/other/update false', ''):
                    inspect.return_value = invalid
                    with self.assertRaises(ValueError):
                        mobile_builds.main(package, 'apk=2')
                publish.assert_called_once()
