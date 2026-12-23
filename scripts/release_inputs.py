"""Consume tagged distributions without granting the application write access to its dependencies."""
import argparse
import hashlib
import json
import os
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
    tree = read('git', 'ls-files', '--stage', '--', path).split()
    if tree and tree[0] == '160000' and tree[1] != revision:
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


def verify_server_image(record, repository, version, revision):
    """The owner supplies exactly one prod image for the selected Go release."""
    repo = 'ghcr.io/' + repository.lower()
    images = record['images']
    if (record.get('version') != version or record.get('revision') != revision or len(images) != 1
            or images[0].get('service') != 'server'
            or images[0].get('reference') != f'{repo}:{version}-go-prod'
            or not re.fullmatch(re.escape(repo) + '@sha256:[0-9a-f]{64}', images[0].get('digest', ''))
            or not re.fullmatch('sha256:[0-9a-f]{64}', images[0].get('imageId', ''))):
        raise ValueError('Server image does not match the selected release')


def stage_server_image(repository, version, revision, destination):
    with tempfile.TemporaryDirectory() as work:
        subprocess.run(['gh', 'release', 'download', 'v' + version, '-R', repository,
                        '--dir', work, '-p', 'published-images.json'], check=True)
        inventory = Path(work) / 'published-images.json'
        verify_server_image(json.loads(inventory.read_text()), repository, version, revision)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(inventory, destination)


def external_owners(project, language):
    for role, path in [('frontend', 'frontend'), ('server', 'server/app')]:
        name = project.get(role)
        if name is None or (role == 'server' and language != 'go'):
            continue
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', name) or name == project['project']:
            raise ValueError(f'Invalid {role} release owner')
        yield role, name, path


def stage_inputs(project, owner, version, frontend, language, candidate=False, server_only=False, server_image=None):
    """The embedded frontend is built locally before tagging and by the app tag for publication."""
    selected = {}
    if not server_only and not project.get('frontend') and not candidate:
        stage('frontend', owner + '/' + project['project'], version, frontend, read('git', 'rev-parse', 'HEAD'))
    for role, name, path in external_owners(project, language):
        if server_only and role == 'frontend':
            continue
        repo = owner + '/' + name
        # A GitLab preview may precede the owner tag. Never substitute source for
        # a broken release or publish a preview as a verified distribution.
        if candidate and not read('git', 'ls-remote', '--tags', 'https://github.com/' + repo + '.git',
                                  'refs/tags/v' + version):
            source = frontend / 'package.json' if role == 'frontend' else Path(path) / 'go/go.mod'
            if not source.is_file():
                raise ValueError(f'Missing {repo} v{version} and local preview source')
            continue
        revision = owner_revision(repo, version, path)
        if candidate and name == os.environ.get('LAB_UPSTREAM_PROJECT') and (
                version != os.environ.get('LAB_UPSTREAM_VERSION') or revision != os.environ.get('LAB_UPSTREAM_REVISION')):
            raise ValueError('Owner release differs from downstream trigger')
        if role == 'server' and server_image is not None:
            stage_server_image(repo, version, revision, server_image)
            selected[role] = revision
            continue
        destination = frontend if role == 'frontend' else Path(path) / 'go/build/libs'
        stage(role, repo, version, destination, revision)
        selected[role] = revision
    return selected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('version')
    parser.add_argument('repository')
    parser.add_argument('frontend', type=Path)
    parser.add_argument('language')
    parser.add_argument('--services', choices=('server', 'server,nginx', 'server,nginx,minio'), default='server,nginx')
    parser.add_argument('--server-image', type=Path, help='Consume the external Go image inventory instead of rebuilding it')
    args = parser.parse_args()
    if not re.fullmatch(r'\d+\.\d+\.\d+', args.version):
        parser.error('Expected a numeric product version')
    project = json.loads(Path('config/ci/project.json').read_text())
    owner, product = args.repository.split('/')
    if project['project'] != product:
        parser.error('Project identity mismatch')
    stage_inputs(project, owner, args.version, args.frontend, args.language,
                 server_only=args.services == 'server', server_image=args.server_image)


if __name__ == '__main__':
    main()
