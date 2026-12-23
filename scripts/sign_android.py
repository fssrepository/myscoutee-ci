"""Sign one verified GitHub Android release locally, using the app's ignored keystore."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from zipfile import ZipFile

from frontend import MOBILE, verify_bundle


def properties(file):
    return dict(row.split('=', 1) for row in file.read_text().splitlines() if '=' in row and not row.startswith('#'))


def inputs(directory, version, revision):
    manifest = json.loads((directory / 'frontend-packages.json').read_text())
    if not re.fullmatch(r'\d+\.\d+\.\d+', version) or (manifest['version'], manifest['revision']) != (version, revision):
        raise ValueError('Unexpected release version or commit')
    paths = []
    web, = [e for e in manifest['packages'] if e['target'] == 'web']
    for target, ext in [('android', 'apk'), ('android-bundle', 'aab')]:
        row, = [e for e in manifest['packages'] if e['target'] == target]
        path = directory / f'frontend-{version}-android-unsigned.{ext}'
        if (row['file'] != path.name or path.is_symlink() or row['web'] != web['sha256']
                or row['version'] != version or row['revision'] != revision
                or row['sha256'] != sha256(path.read_bytes()).hexdigest()):
            raise ValueError('Unexpected Android release input')
        paths.append(path)
    verify_bundle(*paths, signed=False)
    return paths


def sign(directory, version):
    android = MOBILE / 'android'
    revision = subprocess.check_output(['git', 'rev-parse', '--verify', f'refs/tags/v{version}^{{commit}}'],
                                       cwd=MOBILE, text=True).strip()
    apk, aab = inputs(directory, version, revision)
    cfg = properties(android / 'app.properties')
    local = android / 'local.properties'
    sdk = (properties(local).get('sdk.dir') if local.exists() else None) or os.environ['ANDROID_HOME']
    tools = Path(sdk) / 'build-tools/36.0.0'
    label = subprocess.check_output([tools / 'aapt', 'dump', 'badging', apk], text=True).splitlines()[0]
    for key, value in [('name', cfg['applicationId']), ('versionCode', cfg['versionCode']), ('versionName', version)]:
        if f"{key}='{value}'" not in label:
            raise ValueError(f'Unexpected APK {key}')
    with ZipFile(apk) as archive:
        stamp = json.loads(archive.read('assets/www/app-version.json'))
        if stamp['gitSha'] != revision[:12] or stamp['version'] != version:
            raise ValueError('Embedded web release differs from the tag')
    props = properties(android / 'keystore.properties')
    store = android / props['storeFile']
    alias = props['keyAlias']
    env = dict(os.environ, STORE_PASS=props['storePassword'], KEY_PASS=props['keyPassword'])
    destination = directory / 'signed'
    if destination.exists():
        raise FileExistsError(destination)
    with tempfile.TemporaryDirectory(dir=directory) as work:
        out = Path(work) / 'signed'
        out.mkdir(mode=0o700)
        signed_apk, signed_bundle = [out / f'frontend-{version}-android.{ext}' for ext in ['apk', 'aab']]
        subprocess.run([tools / 'apksigner', 'sign', '--ks', store, '--ks-key-alias', alias,
                        '--ks-pass', 'env:STORE_PASS', '--key-pass', 'env:KEY_PASS',
                        '--v4-signing-enabled', 'false', '--out', signed_apk, apk], env=env, check=True)
        subprocess.run(['jarsigner', '-keystore', store, '-storepass:env', 'STORE_PASS',
                        '-keypass:env', 'KEY_PASS', '-signedjar', signed_bundle, aab, alias], env=env, check=True)
        subprocess.run([tools / 'zipalign', '-c', '-P', '16', '4', signed_apk], check=True)
        subprocess.run([tools / 'apksigner', 'verify', signed_apk], check=True)
        subprocess.run(['jarsigner', '-verify', signed_bundle], check=True)
        verify_bundle(signed_apk, signed_bundle, signed=True)
        out.rename(destination)
    print(destination)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('version')
    parser.add_argument('directory', type=Path)
    args = parser.parse_args()
    sign(args.directory, args.version)
