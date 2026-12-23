import os
from pathlib import Path
import subprocess
import tempfile
import unittest


class PublishImages(unittest.TestCase):
    def test_only_unknown_blob_retries_and_waits_for_the_last_layer(self):
        script = Path(__file__).resolve().parents[1] / 'scripts/publish-images.sh'
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            publisher = tmp / 'release/build/publish-images.sh'
            publisher.parent.mkdir(parents=True)
            publisher.write_text("""
echo push >> attempts
if [[ $(wc -l < attempts) -lt "$SUCCEED_ON" ]]; then
    echo "$ERROR" >&2
    exit 1
fi
""")
            sleep = tmp / 'sleep'
            sleep.write_text('#!/bin/sh\necho "$1" >> waits\n')
            sleep.chmod(0o755)
            for error, succeed_on, count, status in (
                ('unknown blob', 4, 4, 0), ('unknown blob', 7, 6, 1), ('denied', 2, 1, 1)
            ):
                with self.subTest(error=error, succeed_on=succeed_on):
                    for file in ('attempts', 'waits'):
                        (tmp / file).write_text('')
                    env = dict(os.environ, PACKAGING=directory, RUNNER_TEMP=directory,
                               ERROR=error, SUCCEED_ON=str(succeed_on), PATH=directory + ':' + os.environ['PATH'])
                    result = subprocess.run(['bash', script], cwd=tmp, env=env, capture_output=True)
                    self.assertEqual(result.returncode, status)
                    self.assertEqual((tmp / 'attempts').read_text().split(), ['push'] * count)
                    self.assertEqual((tmp / 'waits').read_text().split(), [str(10 * i) for i in range(1, count)])
