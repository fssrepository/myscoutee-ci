#!/usr/bin/env python3
"""Materialize each repository's thin, versioned config/ci entry from the catalog."""
import argparse
import hashlib
import shutil
import subprocess
import json
import re
from pathlib import Path
from catalog import read_catalog, MANUAL_BUILD_TYPES, consumers
from project import bind_server_base


def files(name,spec):
    descriptor={'project':name,**{k:v for k,v in spec.items() if k!='workspace_path'}}
    variables={**spec.get('variables',{}),'LAB_APPLICATION':str(spec['type']=='application').lower(),
               'LAB_FRONTEND':str(spec['type']=='frontend').lower(),'LAB_HEAVY_BUILD':str(spec['type'] in MANUAL_BUILD_TYPES).lower()}
    include=('include:\n  - local: /.gitlab-ci.yml\n' if spec['type']=='ci' else
        'include:\n  - project: "$LAB_CI_PATH"\n    ref: "$LAB_CI_REF"\n    file: /ci/project.gitlab-ci.yml\n')
    if 'matrix' in spec:
        matrix=spec['matrix']
        variables.update(SERVER_LANGUAGE=matrix['server'],FRONTEND_FRAMEWORK=matrix['frontend'],
                         MOBILE_TARGETS=json.dumps(matrix['mobile'],separators=(',',':')))
    if 'targets' in spec:
        include+='    inputs:\n      targets: '+json.dumps(spec['targets'])+'\n'
    if name in ('myscoutee-base','myscoutee-frontend','myscoutee','myscoutee-template'):
        include += """    rules:
      - if: '$LAB_MATRIX_CHECK != "true"'
  - project: "$LAB_CI_PATH"
    ref: "$LAB_CI_REF"
    file: /ci/matrix.gitlab-ci.yml
    rules:
      - if: '$LAB_MATRIX_CHECK == "true"'
"""
        targets = spec['targets'] if 'targets' in spec else ['web', *spec['matrix']['mobile']]
        include+='    inputs:\n      targets: '+json.dumps(targets)+'\n'
    pipeline='# Shared steps are pinned by the lab bootstrap; project settings stay here.\n'+include
    pipeline+='variables:\n'+''.join('  '+k+': '+json.dumps(v)+'\n' for k,v in sorted(variables.items()))
    actions=(Path(__file__).resolve().parents[1]/'examples/github-actions.yml').read_text()
    if 'netcup' not in spec.get('deploy', []):
        # Keep the optional Netcup input and its environment binding together.
        actions=re.sub(r'^      mobile_builds:\n(?:        [^\n]*\n)+', '', actions, flags=re.M)
        actions=re.sub(r'^      LAB_MOBILE_BUILDS: .*\n', '', actions, flags=re.M)
    return {'project.json':json.dumps(descriptor,indent=2)+'\n','pipeline.yml':pipeline,
            'github-actions.yml':actions}


def bind_snapshot(workspace, distribution):
    """Use the verified Base distribution, native package locks and the pinned Go checkout."""
    manifest=json.loads((distribution/'base-packages.json').read_text())
    version,revision=manifest['version'],manifest['revision']
    if not re.fullmatch(r'\d+\.\d+\.\d+-snapshot',version) or not re.fullmatch('[a-f0-9]{40}',revision):
        raise ValueError('Expected a Base snapshot at a Git commit')
    if subprocess.check_output(['git','rev-parse','HEAD'],cwd=workspace/'myscoutee-base',text=True).strip()!=revision:
        raise ValueError('Check out the Base revision identified by the snapshot')
    projects=read_catalog()
    sources={}
    for entry in manifest['packages']:
        archive=distribution/entry['file']
        if (entry['target'] in sources or Path(entry['file']).name!=entry['file'] or archive.is_symlink() or entry['revision']!=revision
                or entry['version']!=version+'-'+entry['target']
                or hashlib.sha256(archive.read_bytes()).hexdigest()!=entry['sha256']):
            raise ValueError('Base snapshot integrity mismatch')
        sources[entry['target']]=archive
    if list(sources)!=projects['myscoutee-base']['targets']:
        raise ValueError('The snapshot must cover the selected application targets')
    catalog=Path(__file__).resolve().parents[1]/'ci/projects.json'
    data=json.loads(catalog.read_text())
    for name in consumers(projects,'myscoutee-base'):
        spec=projects[name]
        root=(workspace/spec.get('workspace_path',name)).resolve()
        app=root/'frontend' if spec['type']=='application' else root
        matrix=spec['matrix']
        if spec['type']!='source':
            cache=root/'build/snapshots'
            cache.mkdir(parents=True,exist_ok=True)
            framework=matrix['frontend']
            components=workspace/'myscoutee-base/build/snapshots'
            web=[sources[framework]]
            lock=json.loads((workspace/'myscoutee-base/frontend'/framework/'package-lock.json').read_text())
            pin=lock['packages'].get('node_modules/@fssrepository/myscoutee-components',{})
            if pin.get('resolved','').startswith('file:'):
                subprocess.run(['python3','config/packaging/packages.py','snapshot',framework],
                               cwd=workspace/'myscoutee-base',check=True)
                web.append(components/Path(pin['resolved']).name)
            for folder,files in [(framework,web),('mobile',[sources[t] for t in matrix['mobile']])]:
                if not files: continue
                archives=[shutil.copyfile(f,cache/f.name) for f in files]
                subprocess.run(['npm','install','--ignore-scripts','--package-lock-only','--no-fund',
                                '--no-audit',*(['--save-dev'] if folder=='mobile' else []),*archives],
                               cwd=app/folder,check=True)
        if spec['type']!='frontend':
            server=root/'server/app' if spec['type']=='application' else root
            bind_server_base(server,version)
        data[name]['base_snapshot']=revision
    catalog.write_text(json.dumps(data,indent=2)+'\n')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workspace',type=Path)
    parser.add_argument('--check',action='store_true',help='Validate existing entries without writing')
    parser.add_argument('--update',action='store_true',help='Update existing generated CI entries after catalog edits')
    parser.add_argument('--base-snapshot',type=Path,help='Install the selected packages from a verified Base distribution')
    args=parser.parse_args()
    if args.base_snapshot:
        if not args.update or args.check: parser.error('Use --update with --base-snapshot')
        bind_snapshot(args.workspace,args.base_snapshot.resolve())
    for name,spec in read_catalog().items():
        if args.base_snapshot and 'base_snapshot' not in spec: continue
        root=args.workspace/spec.get('workspace_path',name)
        if not (root/'.git').exists(): raise ValueError('Missing checkout: '+name)
        for filename,content in files(name,spec).items():
            path=root/'config/ci'/filename
            if path.exists() and path.read_text()==content: continue
            if args.check: raise ValueError('Missing/stale CI entry: '+name+'/'+filename)
            if path.exists() and not args.update: raise ValueError('Existing CI entry differs; inspect before --update: '+str(path))
            path.parent.mkdir(parents=True,exist_ok=True); path.write_text(content)
        print(name+': config/ci entry verified' if args.check else name+': config/ci entry ready')


if __name__=='__main__': main()
