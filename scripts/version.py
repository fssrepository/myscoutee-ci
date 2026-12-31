#!/usr/bin/env python3
"""Release identity belongs to the pipeline, not to mutable dependency tags."""
import json
from pathlib import Path
import re

VERSION = re.compile(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\Z')
RELEASE = re.compile(r'(?:\[[A-Z][A-Z0-9]*-[0-9]+\]\s+)?release: (major|minor|patch)(?:\s|$)')


def release_kind(title):
    match = RELEASE.match(title)
    return match.group(1) if match else None


def next_version(current, kind):
    match = VERSION.fullmatch(current)
    if not match or kind not in ('major', 'minor', 'patch'):
        raise ValueError('Expected a stable SemVer and major, minor or patch')
    major, minor, patch = map(int, match.groups())
    if kind == 'major':
        return f'{major + 1}.0.0'
    if kind == 'minor':
        return f'{major}.{minor + 1}.0'
    return f'{major}.{minor}.{patch + 1}'


def package_base(version):
    match = VERSION.fullmatch(version)
    if not match:
        raise ValueError('Expected a stable application version')
    return f'{match[1]}.{match[2]}.0'


def release_title(version):
    spec = json.loads(Path('config/ci/project.json').read_text())
    name = spec.get('release_name') or spec.get('project')
    if not VERSION.fullmatch(version):
        raise ValueError('Expected a stable SemVer')
    if not isinstance(name, str) or not name.strip() or name.splitlines() != [name]:
        raise ValueError('Expected a single-line project name')
    return f'{name} {version}'


def plan(baseline, tags, title):
    kind = release_kind(title)
    if kind is None:
        raise ValueError('Release commit must start with release: major, minor or patch')
    candidates = [baseline] + [tag[1:] for tag in tags if tag.startswith('v') and VERSION.fullmatch(tag[1:])]
    if not VERSION.fullmatch(baseline):
        raise ValueError('Invalid baseline version')
    previous = max(candidates, key=lambda value: tuple(map(int, value.split('.'))))
    version = next_version(previous, kind)
    return {'previous': previous, 'version': version, 'kind': kind,
            'delivery': 'deb' if version == package_base(version) else 'partial'}


if __name__ == '__main__':
    import sys
    if sys.argv[1] == '--title':
        print(release_title(sys.argv[2]))
    else:
        print(package_base(sys.argv[1]))
