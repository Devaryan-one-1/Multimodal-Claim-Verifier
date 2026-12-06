"""Inspect an offline release root with build-side readelf; never execute its files."""
import os
from pathlib import Path
import re
import subprocess
import sys

ACL_NAME = re.compile(r'libacl(?:-[A-Za-z0-9_]+)?\.so(?:\..*)?$')


def verify(root):
    def fail(error):
        raise error
    count = 0
    for directory, dirs, files in os.walk(root, followlinks=False, onerror=fail):
        for name in dirs + files:
            path = Path(directory) / name
            if ACL_NAME.fullmatch(name):
                raise ValueError(f'ACL library name in cloud root: {path}')
            if path.is_symlink() or not path.is_file():
                continue
            with path.open('rb') as f:
                if f.read(4) != b'\x7fELF':
                    continue
            count += 1
            dynamic = subprocess.check_output(['readelf', '-dW', str(path)], text=True, env={**os.environ, 'LC_ALL':'C'})
            for soname in re.findall(r'\((?:SONAME|NEEDED)\).*?\[([^\]]+)\]', dynamic):
                if ACL_NAME.fullmatch(Path(soname).name):
                    raise ValueError(f'ACL ELF payload or dependency in {path}: {soname}')
    if not count:
        raise ValueError('No ELF files found in cloud root')
    return count


if __name__ == '__main__':
    print(f'Verified {verify(Path(sys.argv[1]))} ELF files; no libacl payload or linked consumer.')
