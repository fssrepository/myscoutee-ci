"""Publish a verified GitLab distribution under a unique qualification tag."""
from hashlib import sha256
import json
import os
from pathlib import Path
import urllib.request


def main():
    env = os.environ
    if env.get('LAB_MATRIX_CHECK') != 'true' or env.get('CI_PIPELINE_SOURCE') != 'api':
        raise ValueError('This job is limited to explicit qualification pipelines')
    root = Path('build/distribution')
    manifest, = root.glob('*-packages.json')
    data = json.loads(manifest.read_text())
    if not data['packages'] or data['revision'] != env['CI_COMMIT_SHA']:
        raise ValueError('Wrong source revision')
    version = data['version'] + '-qa.' + env['CI_PIPELINE_ID']
    tag = 'v' + version
    project = env['CI_API_V4_URL'] + '/projects/' + env['CI_PROJECT_ID']
    package = project + '/packages/generic/matrix-qualification/' + version
    files = {manifest.name: sha256(manifest.read_bytes()).hexdigest()}
    for entry in data['packages']:
        name = entry['file']
        if (entry['revision'] != data['revision'] or name in files or Path(name).name != name
                or (root / name).is_symlink() or sha256((root / name).read_bytes()).hexdigest() != entry['sha256']):
            raise ValueError('Invalid distribution')
        files[name] = entry['sha256']
    if set(root.iterdir()) != {root / name for name in files}:
        raise ValueError('Unexpected files in the release directory')

    def request(method, url, body=None, mime='application/octet-stream'):
        req = urllib.request.Request(url, data=body, method=method,
            headers={'JOB-TOKEN': env['CI_JOB_TOKEN'], 'Content-Type': mime})
        with urllib.request.urlopen(req, timeout=120) as response:
            return response.read()

    links = []
    for name, checksum in files.items():
        url = package + '/' + name
        request('PUT', url, (root / name).read_bytes())
        if sha256(request('GET', url)).hexdigest() != checksum:
            raise ValueError('Registry bytes differ for ' + name)
        links.append({'name': name, 'url': url, 'link_type': 'package'})
    body = {'tag_name': tag, 'name': 'Matrix qualification ' + version,
            'description': 'Temporary CI verification for ' + data['revision'], 'ref': data['revision'],
            'assets': {'links': links}}
    request('POST', project + '/releases', json.dumps(body).encode(), 'application/json')
    result = json.loads(request('GET', project + '/releases/' + tag))
    if result['commit']['id'] != data['revision'] or len(result['assets']['links']) != len(links):
        raise ValueError('Release revision or links differ')
    print('Verified', tag, len(files), 'files at', data['revision'])


if __name__ == '__main__':
    main()
