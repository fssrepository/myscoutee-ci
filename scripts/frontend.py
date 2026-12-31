"""One production web build, packaged alone or alongside its Android WebView."""
import argparse
import base64
from contextlib import ExitStack, contextmanager
from hashlib import sha256, sha512
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
from zipfile import ZipFile


def matrix():
    path = ROOT / 'config/ci/project.json'
    return json.loads(path.read_text()).get('matrix', {}) if path.exists() else {}


def mobile_targets():
    names = json.loads(os.environ['MOBILE_TARGETS']) if os.environ.get('MOBILE_TARGETS') else matrix().get('mobile', ['android'])
    if (not isinstance(names, list) or any(t not in ('android', 'huawei', 'ios') for t in names)
            or len(names) != len(set(names))):
        raise ValueError('Expected distinct mobile targets')
    return names


def framework():
    name = os.environ.get('FRONTEND_FRAMEWORK') or matrix().get('frontend', 'angular')
    if name not in ('angular', 'react'):
        raise ValueError('Expected FRONTEND_FRAMEWORK=angular or react')
    return name


ROOT = Path.cwd()
FRAMEWORK = framework()
APP = ROOT if (ROOT / FRAMEWORK / 'package.json').is_file() else ROOT / 'frontend'
OWNER = APP if (APP / 'config/ci/project.json').is_file() else ROOT
WEB = APP / FRAMEWORK
MOBILE = APP / 'mobile'
OUTPUT = ROOT / 'build/distribution'
STAGE = ROOT / 'build/frontend'
BASE = '86aaba42c023f7ab5a3199a67c07dbdab2a999d7'

ANDROID_INPUTS = {
    'ANDROID_KEYSTORE_BASE64': 'app/release.keystore',
    'ANDROID_PROPERTIES_BASE64': 'keystore.properties',
    'ANDROID_GOOGLE_SERVICES_BASE64': 'app/google-services.json',
}


def command(*args, cwd=APP, capture=False):
    return subprocess.run(args, cwd=cwd, text=True, check=True,
                          env={k: v for k, v in os.environ.items() if k not in ANDROID_INPUTS},
                          stdout=subprocess.PIPE if capture else None).stdout


def install(path):
    command('npm', 'ci', '--prefer-offline', '--ignore-scripts', '--no-fund', '--no-audit', cwd=path)


def cached_snapshot(pin):
    if not pin or not pin.get('resolved', '').startswith('file:'):
        return None
    directory = MOBILE if pin['version'].endswith('-android') else WEB
    archive = (directory / pin['resolved'][5:]).resolve()
    if archive.parent != (OWNER / 'build/snapshots').resolve() or not archive.is_file():
        return None
    if 'sha512-' + base64.b64encode(sha512(archive.read_bytes()).digest()).decode() != pin['integrity']:
        return None
    return archive


def snapshot(android, candidate=None):
    """Build the selected web workspace at its pinned revision without publishing it."""
    with tempfile.TemporaryDirectory() as name:
        base = Path(name)
        revision = BASE
        if candidate:
            config = json.loads((OWNER / 'config/ci/project.json').read_text())
            revision = config['base_snapshot']
            if not re.fullmatch(r'[0-9a-f]{40}', revision):
                raise ValueError('Pin the Base snapshot to a Git commit')
        command('git', 'init', '-q', cwd=base)
        command('git', 'fetch', '-q', '--depth=1', 'https://github.com/fssrepository/myscoutee-base.git', revision, cwd=base)
        command('git', 'checkout', '-q', '--detach', revision, cwd=base)
        if candidate:
            command('python3', 'config/packaging/packages.py', 'snapshot', WEB.name, cwd=base)
            for archive in (base / 'build/snapshots').glob('*.tgz'):
                copy_snapshot(archive)
        elif WEB.name == 'angular':
            command('python3', '-c', 'from config.packaging.packages import cache_snapshot; cache_snapshot()', cwd=base)
        client = base / 'frontend' / WEB.name
        install(client)
        command('npm', 'run', 'build', cwd=client)
        packages = [client]
        if android:
            packages.append(base / 'mobile' / 'android' if candidate else base / 'mobile')
        for directory in packages:
            info = json.loads(command('npm', 'pack', '--json', '--ignore-scripts',
                                      '--pack-destination', base, cwd=directory, capture=True))[0]
            package = base / info['filename']
            if directory == client:
                if candidate and (info['version'] != candidate['version'] or info['integrity'] != candidate['integrity']):
                    raise ValueError(f'Base candidate does not match the {WEB.name} lock')
                if candidate:
                    copy_snapshot(package)
                else:
                    command('npm', 'cache', 'add', package)
            else:
                if candidate:
                    pin = android_pin()
                    if info['version'] != pin['version'] or info['integrity'] != pin['integrity']:
                        raise ValueError('Base candidate does not match the Android lock')
                    copy_snapshot(package)
                shutil.copyfile(package, STAGE / 'mobile.tgz')


def copy_snapshot(archive):
    destination = OWNER / 'build/snapshots'
    destination.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(archive, destination / archive.name)


def android_pin():
    lock = MOBILE / 'package-lock.json'
    if not lock.is_file():
        return {}
    return json.loads(lock.read_text())['packages'].get('node_modules/@fssrepository/myscoutee-base-mobile', {})


def prepare_dependencies(android, publish):
    """A plain release lock never needs a source checkout."""
    STAGE.mkdir(parents=True, exist_ok=True)
    if not (WEB / 'package-lock.json').is_file():
        raise ValueError(f'Missing frontend/{WEB.name}/package-lock.json')
    deps = json.loads((WEB / 'package-lock.json').read_text())['packages']
    components = deps.get('node_modules/@fssrepository/myscoutee-components')
    if WEB.name == 'angular' and not components:
        raise ValueError('Missing Angular Components lock')
    base = deps.get('node_modules/@fssrepository/myscoutee-base', {})
    mobile = android_pin() if android else {}
    pins = [pin for pin in (components, base, mobile) if pin]
    snapshots = [pin for pin in pins if '-snapshot-' in pin['version']]
    legacy = components and components['version'].endswith('-snapshot')
    if publish and any('-snapshot' in pin['version'] or pin.get('resolved', '').startswith('file:') for pin in pins):
        raise ValueError('Publish and lock the frontend dependencies before tagging the application')
    if snapshots:
        if base not in snapshots or not all(pin['version'].endswith('-snapshot-' + WEB.name)
                                             for pin in snapshots if pin is not mobile):
            raise ValueError('Snapshot and selected frontend must match')
        if mobile in snapshots and mobile['version'] != base['version'].removesuffix(WEB.name) + 'android':
            raise ValueError('Android and web must use one Base snapshot')
        local = [cached_snapshot(pin) for pin in snapshots]
        if all(local):
            if mobile in snapshots:
                shutil.copyfile(local[snapshots.index(mobile)], STAGE / 'mobile.tgz')
        else:
            snapshot(mobile in snapshots, base)
    elif not publish and os.environ.get('CI') == 'true' and (legacy or (WEB.name == 'react' and not components)):
        snapshot(android)


def web(version, android, publish):
    prepare_dependencies(android, publish)
    if publish and json.loads((WEB / 'package.json').read_text())['version'] != version:
        raise ValueError('Tag and frontend version must agree')
    install(WEB)
    if flag('SKIP_FRONTEND_TESTS', 'false'):
        print('::notice::Skipping frontend unit tests (SKIP_FRONTEND_TESTS=true)')
    else:
        command('npm', 'test', '--', '--watch=false', cwd=WEB)
    command('npm', 'run', 'build:prod', cwd=WEB)
    if json.loads((WEB / 'prod/app-version.json').read_text())['version'] != version:
        raise ValueError('Unexpected stamped version')
    command('tar', '--sort=name', '--mtime=@0', '--owner=0', '--group=0', '--numeric-owner',
            '--mode=u+rwX,go+rX,go-w', '-czf', STAGE / 'web.tar.gz', '-C', WEB / 'prod', '.')


def flag(name, default):
    value = os.environ.get(name) or default
    if value not in ('true', 'false'):
        raise ValueError(f'{name} must be true or false')
    return value == 'true'


@contextmanager
def android_inputs(signed):
    # Local builds can use their ignored files. CI inputs exist only for this build.
    with ExitStack() as stack:
        for key, name in ANDROID_INPUTS.items():
            value = os.environ.get(key)
            if value and (signed or key == 'ANDROID_GOOGLE_SERVICES_BASE64'):
                path = MOBILE / 'android' / name
                with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'wb') as file:
                    stack.callback(path.unlink, missing_ok=True)
                    file.write(base64.b64decode(value, validate=True))
        yield


def prepare_web():
    prod = WEB / 'prod'
    with tarfile.open(STAGE / 'web.tar.gz') as archive:
        if not prod.exists():
            with tempfile.TemporaryDirectory(dir=WEB) as name:
                archive.extractall(name, filter='data')
                Path(name).rename(prod)
            return
        files = {f.relative_to(prod) for f in prod.rglob('*') if f.is_file()}
        for entry in archive:
            if entry.isdir():
                continue
            path = Path(entry.name)
            if (not entry.isfile() or path not in files
                    or archive.extractfile(entry).read() != (prod / path).read_bytes()):
                raise ValueError(f'Existing {WEB.name}/prod differs from the web build')
            files.remove(path)
        if files:
            raise ValueError(f'Unexpected files in {WEB.name}/prod')


def android_build(signed, store='android'):
    prepare_web()
    if (STAGE / 'mobile.tgz').is_file():
        if '-snapshot-android' in android_pin().get('version', ''):
            pin = android_pin()
            destination = (MOBILE / pin['resolved'].removeprefix('file:')).resolve()
            if destination.parent != (OWNER / 'build/snapshots').resolve():
                raise ValueError('Android snapshots must be local package archives')
            destination.parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(STAGE / 'mobile.tgz', destination)
        else:
            command('npm', 'cache', 'add', STAGE / 'mobile.tgz')
    install(MOBILE)
    with android_inputs(signed):
        options = ['-Pmobile.store=huawei'] if store == 'huawei' else []
        command('npm', 'run', 'android', '--', *options, 'testProdDebugUnitTest', 'assembleProdRelease',
                'bundleProdRelease', cwd=MOBILE)
    suffix = '' if signed else '-unsigned'
    output = MOBILE / ('huawei' if store == 'huawei' else 'android/app') / 'build/outputs'
    apk = output / f'apk/prod/release/app-prod-release{suffix}.apk'
    flags = [] if signed else ['--unsigned']
    command('npm', 'run', 'verify:apk', '--', *flags, apk, cwd=MOBILE)
    bundle = output / 'bundle/prodRelease/app-prod-release.aab'
    verify_bundle(apk, bundle, signed)
    return apk, bundle


def ios_build():
    prepare_web()
    install(MOBILE)
    command('npm', 'run', 'ios', '--', 'prod', '--test', cwd=MOBILE)
    products = MOBILE / 'ios/build/project/build/DerivedData/Build/Products/Debug-iphonesimulator'
    app, = products.glob('*.app')
    output = STAGE / 'ios-simulator.zip'
    command('ditto', '-c', '-k', '--keepParent', app, output)
    return [output]


def verify_bundle(apk, bundle, signed):
    with ZipFile(apk) as package, ZipFile(bundle) as archive:
        files = set(archive.namelist())
        if not {'BundleConfig.pb', 'base/manifest/AndroidManifest.xml', 'base/dex/classes.dex'} <= files:
            raise ValueError('Incomplete Android App Bundle')
        if any(f.endswith(('.keystore', '.jks', 'keystore.properties', 'local.properties', 'google-services.json'))
               for f in files):
            raise ValueError('Private build input found in Android App Bundle')
        signature = any(re.fullmatch(r'META-INF/[^/]+[.](RSA|DSA|EC)', f, re.I) for f in files)
        if signature != signed:
            raise ValueError('Unexpected Android App Bundle signing state')
        expected = {f for f in package.namelist() if f.startswith(('assets/', 'lib/'))}
        actual = {f[5:] for f in files if f.startswith(('base/assets/', 'base/lib/'))}
        if ('assets/www/app-version.json' not in expected or expected != actual
                or any(package.read(f) != archive.read('base/' + f) for f in expected)):
            raise ValueError('Android App Bundle and APK payloads differ')


def publish_unsigned_apk():
    from project import publish_maven_file, required
    manifest = json.loads((OUTPUT / 'frontend-packages.json').read_text())
    version = manifest['version']
    if (not re.fullmatch(r'\d+\.\d+\.\d+', version) or required('GITHUB_REF') != 'refs/tags/v' + version
            or manifest['revision'] != required('FRONTEND_REVISION')):
        raise ValueError('Unexpected frontend release tag or revision')
    entry, = [item for item in manifest['packages'] if item['target'] == 'android']
    apk = OUTPUT / f'frontend-{version}-android-unsigned.apk'
    if apk.is_symlink():
        raise ValueError('Unexpected APK symlink')
    payload = apk.read_bytes()
    if (entry['file'] != apk.name or entry['revision'] != manifest['revision']
            or entry['version'] != version or entry['sha256'] != sha256(payload).hexdigest()):
        raise ValueError('Expected the verified unsigned APK')
    repository = required('GITHUB_REPOSITORY')
    artifact = repository.split('/')[-1].lower() + '-android-unsigned'
    if not re.fullmatch(r'[a-z0-9_.-]+', artifact):
        raise ValueError('Unexpected artifact name')
    prefix = f'com/raxim/myscoutee/{artifact}/{version}/{artifact}-{version}'
    pom = f"""<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <groupId>com.raxim.myscoutee</groupId>
  <artifactId>{artifact}</artifactId>
  <version>{version}</version>
  <packaging>apk</packaging>
</project>
"""
    for suffix, data in [('.apk', payload), ('.pom', pom.encode())]:
        publish_maven_file(repository, required('GITHUB_ACTOR'), prefix + suffix, data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=['plan', 'snapshot', 'build', 'web', 'android', 'huawei', 'ios', 'collect', 'publish-unsigned-apk'])
    parser.add_argument('--publish', action='store_true', help='Require stable dependencies and a matching release version')
    args = parser.parse_args()
    mobile = mobile_targets()
    if args.stage == 'plan':
        print(json.dumps(mobile, separators=(',', ':')))
        return
    enabled = 'android' in mobile or 'huawei' in mobile
    if args.stage == 'snapshot':
        prepare_dependencies(enabled, args.publish)
        return
    if args.stage == 'publish-unsigned-apk':
        publish_unsigned_apk()
        return
    version = os.environ.get('MYSCOUTEE_VERSION') or json.loads((WEB / 'package.json').read_text())['version']
    if not re.fullmatch(r'\d+\.\d+\.\d+', version):
        raise ValueError('Expected a numeric frontend version')
    signed = enabled and flag('ANDROID_SIGN', 'false')
    os.environ['ANDROID_SIGN'] = 'true' if signed else 'false'
    revision = command('git', 'rev-parse', 'HEAD', capture=True).strip()
    os.environ.update(MYSCOUTEE_VERSION=version, SOURCE_DATE_EPOCH=command(
        'git', 'show', '-s', '--format=%ct', 'HEAD', capture=True).strip())
    targets = {'web': {'web': f'frontend-{version}-web.tar.gz'}}
    for target in mobile:
        if target == 'ios':
            targets[target] = {'ios-simulator': f'frontend-{version}-ios-simulator.zip'}
        else:
            suffix = '' if signed else '-unsigned'
            stem = f'frontend-{version}-{target}{suffix}'
            targets[target] = {target: stem + '.apk', target+'-bundle': stem + '.aab'}
    if args.stage == 'build':
        web(version, enabled, args.publish)
        return
    if args.stage in targets:
        out = ROOT / 'build/packages' / args.stage
        out.mkdir(exist_ok=True, parents=True)
        if args.stage == 'web':
            sources = [STAGE / 'web.tar.gz']
        elif args.stage == 'ios':
            sources = ios_build()
        else:
            sources = android_build(signed, args.stage)
        web_hash = sha256((STAGE / 'web.tar.gz').read_bytes()).hexdigest()
        records = []
        for (target, name), source in zip(targets[args.stage].items(), sources, strict=True):
            shutil.copyfile(source, out / name)
            records.append(dict(revision=revision, version=version, target=target, file=name,
                                sha256=sha256(source.read_bytes()).hexdigest(), web=web_hash))
        (out / 'package.json').write_text(json.dumps(records, indent=2) + '\n')
        return
    if args.stage != 'collect':
        parser.error('Requested mobile target is disabled')
    records = []
    packages = {}
    for stage, names in targets.items():
        out = ROOT / 'build/packages' / stage
        entries = json.loads((out / 'package.json').read_text())
        for (target, name), entry in zip(names.items(), entries, strict=True):
            file = out / name
            if (entry['target'] != target or entry['revision'] != revision or entry['version'] != version
                    or entry['file'] != name or file.is_symlink() or entry['sha256'] != sha256(file.read_bytes()).hexdigest()
                    or entry['web'] != (records[0] if records else entry)['sha256']):
                raise ValueError('Frontend versions, revisions, web payloads or hashes differ')
            records.append(entry)
            packages[name] = file
    OUTPUT.mkdir(exist_ok=True, parents=True)
    if set(OUTPUT.iterdir()) - {OUTPUT / name for name in packages} - {OUTPUT / 'frontend-packages.json'}:
        raise ValueError('Use a clean distribution directory for another version or target selection')
    for name, file in packages.items():
        shutil.copyfile(file, OUTPUT / name)
    (OUTPUT / 'frontend-packages.json').write_text(json.dumps(
        dict(version=version, revision=revision, packages=records), indent=2) + '\n')


if __name__ == '__main__':
    main()
