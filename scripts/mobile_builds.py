"""Apply channel build numbers through the existing read-only API update mount."""
import fcntl
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


def parse(entries):
    builds = {}
    for entry in entries:
        match = re.fullmatch(r'(apk|play|huawei|ios)=(0|[1-9][0-9]{0,9})', entry)
        if not match or match[1] in builds or int(match[2]) > 2147483647:
            raise ValueError('Expected unique channel=build entries, for example apk=2,play=3')
        builds[match[1]] = int(match[2])
    return builds


def publish(directory, updates):
    # Serialize read/merge/rename, including concurrent releases for other stores.
    fd = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        path = directory / 'mobile-builds.properties'
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError('Expected a regular mobile build file')
        previous = path.read_text(encoding='ascii') if path.exists() else ''
        values = parse(previous.splitlines())
        values.update(updates)
        content = ''.join(f'{key}={value}\n' for key, value in sorted(values.items()))
        if content == previous:
            return
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as output:
            try:
                output.write(content.encode('ascii'))
                output.flush()
                os.fchmod(output.fileno(), 0o644)
                os.fsync(output.fileno())
                os.replace(output.name, path)
                os.fsync(fd)
            finally:
                Path(output.name).unlink(missing_ok=True)
    finally:
        os.close(fd)


def main(package, selection):
    updates = parse(selection.split(','))
    if package == '--check':
        return
    if package not in ('myscoutee', 'myscoutee-template'):
        raise ValueError('Unsupported mobile deployment')
    directory = Path('/etc') / package / 'update'
    mount = subprocess.check_output([
        'docker', 'inspect', '--format',
        '{{range .Mounts}}{{if eq .Destination "/etc/myscoutee/update"}}{{.Source}} {{.RW}}{{end}}{{end}}',
        package], text=True).strip()
    if mount != f'{directory} false' or directory.resolve() != directory:
        raise ValueError('Expected the installed API read-only update directory')
    publish(directory, updates)
    print('Published mobile builds:', selection)


if __name__ == '__main__':
    main(*sys.argv[1:])
