"""Assemble the Debian portion of the immutable serving image from the tested builder."""
import json
import os
from pathlib import Path
import subprocess
import sys

# Whole installed payloads, not files removed from a live dpkg installation.
# Python, model and application files are copied separately by Docker.
PACKAGES = """
base-files ca-certificates netbase tzdata openssl openssl-provider-legacy
libc6 libc-bin gcc-14-base libgcc-s1 libstdc++6 libssl3t64 libsqlite3-0
libbz2-1.0 libcrypt1 libdb5.3t64 libffi8 libgdbm6t64 liblzma5 zlib1g
libreadline8t64 readline-common libncursesw6 libtinfo6 ncurses-base
libuuid1 libblkid1 libmount1 libselinux1 libpcre2-8-0 libzstd1
""".split()


def query(*args):
    return subprocess.check_output(['dpkg-query', *args], text=True)


def assemble(root):
    root.mkdir()  # fail rather than reuse stale files
    adm = root / 'var/lib/dpkg'
    (adm / 'info').mkdir(parents=True)
    keep = set()

    def retain(path):
        # Resolve only the parent (Debian merged-/usr). Preserve the final link.
        p = path.parent.resolve(strict=True) / path.name
        if p.is_symlink() or p.is_file():
            keep.add(str(p.relative_to('/')))
        elif not p.is_dir():
            raise ValueError(f'Unsupported runtime file: {p}')

    status, records = [], []
    for pkg in PACKAGES:
        fields = query('-W', '-f=${db:Status-Status}\t${binary:Package}\t${Version}\t${source:Package}\t${source:Version}', pkg).split('\t')
        state, binary, version, source, source_version = fields
        if state != 'installed' or binary.split(':')[0] != pkg:
            raise ValueError(f'Missing build dependency: {pkg}')
        records.append(dict(name=binary, version=version, source=source, source_version=source_version))
        status.append(query('-s', pkg).strip())
        paths = []
        # Read the package-owned paths, without dpkg-query's diversion annotations.
        for entry in (Path('/var/lib/dpkg/info') / (binary + '.list')).read_text().splitlines():
            if not entry.startswith('/'):
                raise ValueError(f'Unexpected dpkg file list for {pkg}: {entry}')
            path = Path(entry)
            if os.path.lexists(path):
                retain(path)
                paths.append(entry)
        (adm / 'info' / (binary + '.list')).write_text('\n'.join(paths) + '\n')
    (adm / 'status').write_text('\n\n'.join(status) + '\n')

    # Generated configuration/files not included in Debian's .list files.
    for name in ('bin', 'sbin', 'lib', 'lib64'):
        path = Path('/') / name
        if path.is_symlink():
            retain(path)
    for name in ('/etc/passwd', '/etc/group', '/etc/nsswitch.conf', '/etc/os-release',
                 '/etc/debian_version', '/etc/localtime', '/etc/ssl/openssl.cnf',
                 '/usr/share/doc/libsqlite3-0/verifier-library.sha256'):
        retain(Path(name))
    for directory in ('/etc/ssl/certs', '/usr/share/verifier/backports'):
        for path in Path(directory).rglob('*'):
            retain(path)
    # A tar manifest preserves modes, symlinks and hard links; do not recurse
    # into shared directories and accidentally bring along unselected packages.
    archive = root.parent / 'cloud-system.tar'
    subprocess.run(['tar', '-C', '/', '-cf', str(archive), '--no-recursion', '--null', '-T', '-'],
                   input=b'\0'.join(os.fsencode(n) for n in sorted(keep)) + b'\0', check=True)
    subprocess.run(['tar', '-C', str(root), '-xf', str(archive)], check=True)
    archive.unlink()

    catalog = root / 'usr/share/verifier/cloud-packages.json'
    catalog.write_text(json.dumps(records, indent=2) + '\n')
    for path in ('var/lib/verifier', 'backups', 'backup-secrets', 'home/verifier'):
        folder = root / path
        folder.mkdir(parents=True, exist_ok=True)
        folder.chmod(0o700)
        os.chown(folder, 10001, 10001)
    (root / 'tmp').mkdir(exist_ok=True)
    (root / 'tmp').chmod(0o1777)


if __name__ == '__main__':
    assemble(Path(sys.argv[1]).resolve())
