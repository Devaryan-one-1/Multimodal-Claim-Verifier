"""Record reviewed Debian rebuilds and verify their installed library bytes."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess

ROOT = Path('/usr/share/verifier/backports')
SOURCES = {'sqlite3': 'libsqlite3', 'util-linux': 'libmount'}


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def library_path(source, path):
    return bool(re.fullmatch(
        r'/usr/lib/[A-Za-z0-9_-]+/' + SOURCES[source] + r'\.so\.[0-9.]+', path))


def capture(source, script, patches, checksums, output):
    """Called only after the existing package build and tests return success."""
    packages, versions, architectures = {}, set(), set()
    for archive in sorted(Path(output).parent.glob('*.deb')):
        def field(name):
            return subprocess.check_output(['dpkg-deb', '-f', str(archive), name], text=True).strip()
        name, version, src = field('Package'), field('Version'), field('Source')
        # Debian omits Source when source and binary name/version are equal.
        match = re.fullmatch(r'([a-z0-9+.-]+)(?: \(([^)]+)\))?', src or name)
        if not match or match[1] != source or name in packages:
            raise ValueError('Unexpected or duplicate exported package')
        packages[name] = version
        versions.add(match[2] or version)
        architectures.add(field('Architecture'))
    if not packages or len(versions) != 1 or len(architectures) != 1:
        raise ValueError('Inconsistent package provenance')
    payload = {}
    for line in Path(checksums).read_text().splitlines():
        sha, path = line.split(None, 1)
        path = '/' + path.lstrip('*/')
        if not re.fullmatch(r'[0-9a-f]{64}', sha) or not library_path(source, path):
            raise ValueError('Unexpected payload checksum')
        payload[path] = sha
    if len(payload) != 1:
        raise ValueError('Expected exactly one reviewed runtime library')
    evidence = {
        'schema': 1, 'source': source, 'source_version': versions.pop(),
        'architecture': architectures.pop(), 'build_script_sha256': digest(script),
        'patches': {p.name: digest(p) for p in sorted(Path(patches).glob('*.patch'))},
        'packages': packages, 'payload_sha256': payload,
    }
    if not evidence['patches']:
        raise ValueError('Missing patch records')
    Path(output).write_text(json.dumps(evidence, indent=2) + '\n')


def inspect(source, root=ROOT):
    try:
        manifest = json.loads((Path(root) / (source + '.json')).read_text())
        payload = manifest['payload_sha256']
        if not isinstance(payload, dict) or len(payload) != 1:
            raise ValueError('Invalid payload inventory')
        matches = {}
        for path, sha in payload.items():
            if not library_path(source, path):
                raise ValueError('Unexpected library path')
            matches[path] = digest(path) == sha
        return {'manifest': manifest, 'payload_matches': matches}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {'error_type': type(exc).__name__}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', choices=sorted(SOURCES))
    parser.add_argument('script')
    parser.add_argument('patches')
    parser.add_argument('checksums')
    parser.add_argument('output')
    args = parser.parse_args()
    capture(args.source, args.script, args.patches, args.checksums, args.output)
