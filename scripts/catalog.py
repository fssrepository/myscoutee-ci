#!/usr/bin/env python3
"""Workspace ownership and release dependencies; fixtures are not release edges."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TYPES = {'npm', 'angular-library', 'frontend', 'java-base', 'java-client',
         'go-image', 'nginx-image', 'python-deb', 'application', 'source', 'legacy-source', 'ci'}
# Normal compilation is automatic. This recipe's build itself creates a DEB;
# full application releases bundle the DEB during the regular build.
MANUAL_BUILD_TYPES = {'python-deb'}


def read_catalog():
    projects = json.loads((ROOT/'ci/projects.json').read_text())
    # Each product selects one server, one web client and zero or more mobile platforms.
    base, frameworks = [], []
    for app in projects.values():
        if app['type'] != 'application':
            continue
        matrix = app['matrix']
        mobile = matrix['mobile']
        if (matrix['server'] not in ('go','java','rust','python','nodejs','dotnet','php')
                or matrix['frontend'] not in ('angular','react') or not isinstance(mobile,list)
                or any(name not in ('android','huawei','ios') for name in mobile)
                or len(mobile) != len(set(mobile))):
            raise ValueError('Invalid application build matrix')
        for role in ('frontend','server'):
            if role in app:
                projects[app[role]]['matrix'] = matrix
        base.extend([matrix['server'],matrix['frontend'],*mobile])
        frameworks.append(matrix['frontend'])
    projects['myscoutee-base']['targets'] = list(dict.fromkeys(base))
    projects['myscoutee-components']['targets'] = list(dict.fromkeys(frameworks))
    return projects


def order(projects, selected=None):
    result, visiting, visited = [], set(), set()
    def visit(name):
        if name not in projects:
            raise ValueError('Unknown dependency: '+name)
        if name in visiting:
            raise ValueError('Dependency cycle: '+name)
        if name in visited:
            return
        if projects[name]['type'] not in TYPES:
            raise ValueError('Unknown recipe type: '+name)
        visiting.add(name)
        for dependency in projects[name].get('depends_on', []):
            visit(dependency)
        visiting.remove(name)
        visited.add(name)
        result.append(name)
    for name in selected or projects:
        visit(name)
    return result


def consumers(projects, dependency):
    return sorted(name for name, item in projects.items() if dependency in item.get('depends_on', []))


if __name__ == '__main__':
    data = read_catalog()
    for name in order(data):
        print(name, data[name]['type'], '->', ', '.join(consumers(data, name)) or '(no consumers)')
