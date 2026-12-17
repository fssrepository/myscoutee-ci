import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml


class RegistryCredentials(unittest.TestCase):
    def test_only_the_publish_step_can_read_ghcr_and_no_file_contains_the_token(self):
        action = Path(__file__).resolve().parents[1] / '.github/actions/ghcr'
        step = yaml.safe_load((action / 'action.yml').read_text())['runs']['steps'][0]
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            token = 'example-publish-secret'
            job = dict(os.environ, GITHUB_ACTION_PATH=str(action), RUNNER_TEMP=directory,
                       GITHUB_ENV=str(tmp / 'env'), GITHUB_PATH=str(tmp / 'path'))
            job.pop('GHCR_TOKEN', None)
            subprocess.run(['bash', '-ec', step['run']], env=job, check=True)
            config = Path((tmp / 'env').read_text().strip().split('=', 1)[1])
            data = json.loads((config / 'config.json').read_text())
            self.assertEqual(data, {'credHelpers': {'ghcr.io': 'myscoutee-ghcr'}})
            helper = Path((tmp / 'path').read_text().strip()) / 'docker-credential-myscoutee-ghcr'
            publish = dict(job, GITHUB_REPOSITORY_OWNER='owner', GHCR_TOKEN=token)
            for verb, request, env in [('store', token, publish), ('get', 'ghcr.io.example', publish),
                                       ('get', 'ghcr.io', job), ('get', 'ghcr.io', publish)]:
                result = subprocess.run([helper, verb], input=request, env=env, capture_output=True, text=True)
                if verb == 'get' and request == 'ghcr.io' and env is publish:
                    self.assertEqual(json.loads(result.stdout), {'Username': 'owner', 'Secret': token})
                else:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertNotIn(token, result.stdout + result.stderr)
            for path in tmp.rglob('*'):
                if path.is_file():
                    self.assertNotIn(token, path.read_text())
