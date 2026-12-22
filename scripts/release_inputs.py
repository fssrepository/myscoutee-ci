"""Consume tagged distributions without granting the application write access to its dependencies."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile


def read(*args):
    return subprocess.check_output(args, text=True).strip()


def owner_revision(repository, version, path):
    revision = read('gh', 'api', f'repos/{repository}/commits/v{version}', '--jq', '.sha')
    if not re.fullmatch('[a-f0-9]{40}', revision):
        raise ValueError(f'Invalid release revision for {repository}')
    # A gitlink is an extra source assertion while a consumer still has one.
    tree = read('git', 'ls-tree', 'HEAD', '--', path).split()
    if tree and tree[0] == '160000' and tree[2] != revision:
        raise ValueError(f'{path} does not match {repository} v{version}')
    return revision


def verify(directory, name, version, revision, component):
    manifest = json.loads((directory / name).read_text())
    if manifest['version'] != version or manifest['revision'] != revision:
        raise ValueError(f'Wrong release identity in {name}')
    if component == 'frontend':
        entry, = [e for e in manifest['packages'] if e['target'] == 'web']
        expected = f'frontend-{version}-web.tar.gz'
        if any(e['version'] != version or e['revision'] != revision or e['web'] != entry['sha256']
               for e in manifest['packages']):
            raise ValueError('Frontend packages do not share the same build')
    else:
        entry = manifest
        expected = f'server-{version}-go-linux-amd64'
    file = directory / expected
    if entry['file'] != expected or file.is_symlink() or hashlib.sha256(file.read_bytes()).hexdigest() != entry['sha256']:
        raise ValueError(f'Invalid {component} release bytes')
    return file


def stage(component, repository, version, destination, revision):
    if component == 'frontend':
        manifest, payload = 'frontend-packages.json', f'frontend-{version}-web.tar.gz'
    else:
        manifest, payload = 'server-package.json', f'server-{version}-go-linux-amd64'
    with tempfile.TemporaryDirectory() as name:
        work = Path(name)
        subprocess.run(['gh', 'release', 'download', 'v' + version, '-R', repository,
                        '--dir', name, '-p', manifest, '-p', payload], check=True)
        file = verify(work, manifest, version, revision, component)
        if component == 'frontend':
            with tarfile.open(file) as archive:
                if any(not (entry.isfile() or entry.isdir()) for entry in archive):
                    raise ValueError('Unexpected web archive entry')
                archive.extractall(work / 'web', filter='data')
            stamp = json.loads((work / 'web/app-version.json').read_text())
            if stamp['version'] != version or stamp['gitSha'] != revision[:12]:
                raise ValueError('Web version or commit mismatch')
            shutil.copytree(work / 'web', destination / 'prod')
        else:
            destination.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(file, destination / 'server')
            (destination / 'server').chmod(0o755)
    print(f'Verified {repository} v{version} at {revision}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('version')
    parser.add_argument('repository')
    parser.add_argument('frontend', type=Path)
    parser.add_argument('language')
    args = parser.parse_args()
    if not re.fullmatch(r'\d+\.\d+\.\d+', args.version):
        parser.error('Expected a numeric product version')
    project = json.loads(Path('config/ci/project.json').read_text())
    owner, product = args.repository.split('/')
    if project['project'] != product:
        parser.error('Project identity mismatch')
    repo = owner + '/' + project.get('frontend', product)
    revision = (owner_revision(repo, args.version, 'frontend') if project.get('frontend')
                else read('git', 'rev-parse', 'HEAD'))
    stage('frontend', repo, args.version, args.frontend, revision)
    if args.language == 'go' and project.get('server'):
        repo = owner + '/' + project['server']
        revision = owner_revision(repo, args.version, 'server/app')
        stage('server', repo, args.version, Path('server/app/go/build/libs'), revision)


if __name__ == '__main__':
    main()
