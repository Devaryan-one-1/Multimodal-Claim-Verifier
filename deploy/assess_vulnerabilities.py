"""Assess individual OS findings using image-bound, reviewed build evidence.

This produces a separate report. It never rewrites the raw Trivy scan, invents
a fixed package version, or treats an unreviewed advisory as resolved.
"""
import argparse
from collections import Counter
from datetime import date
import hashlib
import json
from pathlib import Path
import re
import sys

SEVERITIES = {'UNKNOWN', 'LOW', 'MEDIUM', 'HIGH', 'CRITICAL'}
IMAGE_ID = re.compile(r'sha256:[0-9a-f]{64}')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def validate(scan, inventory, image_id, policy):
    require(bool(IMAGE_ID.fullmatch(image_id)), 'Invalid expected image ID')
    require(scan.get('SchemaVersion') == 2 and scan.get('ArtifactType') == 'container_image',
            'Expected a Trivy container-image report')
    metadata = scan.get('Metadata', {})
    require(metadata.get('ImageID') == image_id == inventory.get('image_id'),
            'Scan and inventory must describe the same immutable image')
    require(metadata.get('OS', {}).get('Family') == 'debian' and
            str(metadata.get('OS', {}).get('Name', '')).split('.')[0] == '13',
            'The reviewed policy only covers Debian 13')
    require(inventory.get('schema') == 2 and inventory.get('cloud_only_marker') is True,
            'Missing cloud-image inventory')
    require(inventory.get('os_release', {}).get('ID') == 'debian' and
            inventory.get('os_release', {}).get('VERSION_ID') == '13', 'Inventory OS mismatch')
    require(inventory.get('os_packages', {}).get('available') is True,
            'Package inventory unavailable')
    packages = inventory['os_packages'].get('packages')
    require(isinstance(packages, list) and packages, 'Empty package inventory')
    indexed = {}
    for package in packages:
        require(all(isinstance(package.get(k), str) and package[k]
                    for k in ('name', 'version', 'source', 'source_version')),
                'Invalid package inventory entry')
        name = package['name'].split(':')[0]
        require(name not in indexed, 'Ambiguous package inventory')
        indexed[name] = package
    results = scan.get('Results')
    require(isinstance(results, list) and results and
            any(r.get('Type') == 'debian' and r.get('Class') == 'os-pkgs' for r in results),
            'Missing Debian scan results')
    if inventory['os_packages'].get('provider') == 'cloud-root':
        expected = {f"{name}@{p['version']}" for name, p in indexed.items()}
        observed = {p['ID'] for r in results if r.get('Type') == 'debian' and r.get('Class') == 'os-pkgs'
                    for p in r.get('Packages', [])}
        require(observed == expected and {'libc6', 'libssl3t64', 'libsqlite3-0'} <= indexed.keys(),
                'Incomplete Debian scan of the release filesystem')
        require('libacl1' not in indexed, 'Cloud runtime must not contain libacl1')
    for result in results:
        findings = result.get('Vulnerabilities', [])
        require(isinstance(findings, list), 'Invalid vulnerabilities array')
        for finding in findings:
            require(all(isinstance(finding.get(k), str) and finding[k]
                        for k in ('PkgName', 'InstalledVersion', 'VulnerabilityID', 'Severity')),
                    'Incomplete vulnerability record')
            require(finding['Severity'] in SEVERITIES, 'Invalid vulnerability severity')
    require(policy.get('schema') == 1 and isinstance(policy.get('rules'), list), 'Invalid policy')
    ids, pairs = set(), set()
    for rule in policy['rules']:
        require(rule['id'] not in ids, 'Duplicate assessment rule')
        ids.add(rule['id'])
        require(rule['status'] in {'fixed', 'not_affected'}, 'Invalid assessment status')
        require(rule['kind'] in {'backport', 'absent_paths', 'perl_module'}, 'Invalid evidence kind')
        date.fromisoformat(rule['expires'])
        require(rule['packages'] and rule['vulnerabilities'] and rule['references'], 'Incomplete rule')
        for package in rule['packages']:
            for vulnerability in rule['vulnerabilities']:
                pair = (package, vulnerability)
                require(pair not in pairs, 'Overlapping assessment rules')
                pairs.add(pair)
    return indexed


def evidence_failure(rule, finding, inventory, packages, architecture, tests_passed, today):
    if today >= date.fromisoformat(rule['expires']):
        return 'Review expired'
    if architecture != rule['architecture']:
        return 'Architecture is outside the reviewed scope'
    package = packages.get(finding['PkgName'], {})
    expected_version = rule['packages'][finding['PkgName']]
    if (finding['InstalledVersion'] != expected_version or package.get('version') != expected_version or
            package.get('source') != rule['source'] or package.get('source_version') != rule['source_version']):
        return 'Package or source version does not match the review'
    if any(inventory.get('absent_paths', {}).get(path) != {'present': False}
           for path in rule.get('required_absent_paths', [])):
        return 'Required executable absence was not verified'
    if rule['kind'] == 'backport':
        if not tests_passed:
            return 'Required package regression/audit build has not passed'
        record = inventory.get('backports', {}).get(rule['source'], {})
        manifest = record.get('manifest', {})
        if (manifest.get('schema') != 1 or manifest.get('source') != rule['source'] or
                manifest.get('source_version') != rule['source_version'] or
                manifest.get('architecture') != architecture or
                manifest.get('build_script_sha256') != rule['build_script_sha256'] or
                manifest.get('patches') != rule['patches'] or
                manifest.get('packages', {}).get(finding['PkgName']) != expected_version):
            return 'Reviewed backport build/patch records do not match'
        payload = manifest.get('payload_sha256', {})
        matches = record.get('payload_matches', {})
        if (len(payload) != 1 or set(payload) != set(matches) or
                any(not re.fullmatch(rule['payload_path_pattern'], path) or
                    not re.fullmatch(r'[0-9a-f]{64}', sha) or matches[path] is not True
                    for path, sha in payload.items())):
            return 'Installed library bytes do not match the rebuilt package'
    elif rule['kind'] == 'absent_paths':
        observations = inventory.get('absent_paths', {})
        if any(observations.get(path) != {'present': False} for path in rule['paths']):
            return 'Vulnerable component absence was not verified'
        if rule.get('program') and inventory.get('programs', {}).get(rule['program']) != {'present': False}:
            return 'Vulnerable program is present or its probe failed'
        if any(p['source'] == rule['source'] and name not in rule['allowed_source_packages']
               for name, p in packages.items()):
            return 'Unexpected package from this source needs review'
    elif rule['kind'] == 'perl_module':
        probe = inventory.get('perl_archive_tar', {})
        if probe != {'interpreter_present': True, 'module_load_succeeded': False,
                     'module_missing': True, 'returncode': 2}:
            return 'Archive::Tar absence was not verified'
        if any(p['source'] == 'perl' and name != 'perl-base' for name, p in packages.items()):
            return 'Additional Perl packages need review'
    return None


def assess(scan, inventory, policy, image_id, *, tests_passed=False, today=None):
    packages = validate(scan, inventory, image_id, policy)
    today = today or date.today()
    architecture = scan['Metadata'].get('ImageConfig', {}).get('architecture')
    records = []
    for result in scan['Results']:
        for finding in result.get('Vulnerabilities', []):
            record = {'target': result.get('Target'), 'finding': finding,
                      'status': 'unresolved', 'reason': 'No reviewed evidence rule'}
            if result.get('Type') == 'debian' and result.get('Class') == 'os-pkgs' and finding.get('DataSource', {}).get('ID') == 'debian':
                for rule in policy['rules']:
                    if finding['PkgName'] not in rule['packages'] or finding['VulnerabilityID'] not in rule['vulnerabilities']:
                        continue
                    reason = evidence_failure(rule, finding, inventory, packages, architecture, tests_passed, today)
                    record.update(rule_id=rule['id'], references=rule['references'],
                                  reason=reason or rule['reason'])
                    if reason is None:
                        record['status'] = rule['status']
                    break
            records.append(record)
    unresolved = [r for r in records if r['status'] == 'unresolved']
    return {
        'schema': 1, 'image_id': image_id, 'assessment_date': today.isoformat(),
        'scope': 'This exact cloud image; no claim about eventual hosted runtime controls',
        'summary': {'raw_findings': len(records), 'assessed_findings': len(records) - len(unresolved),
                    'unresolved_findings': len(unresolved),
                    'raw_by_severity': dict(Counter(r['finding']['Severity'] for r in records)),
                    'unresolved_by_severity': dict(Counter(r['finding']['Severity'] for r in unresolved)),
                    'by_status': dict(Counter(r['status'] for r in records)),
                    'release_gate': 'blocked' if unresolved else 'passed'},
        'findings': records,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--scan', required=True)
    parser.add_argument('--inventory', required=True)
    parser.add_argument('--image-id', required=True)
    parser.add_argument('--policy', default=str(Path(__file__).with_name('vulnerability-assessments.json')))
    parser.add_argument('--package-tests-passed', action='store_true')
    args = parser.parse_args()
    try:
        inputs = [Path(path).read_bytes() for path in (args.scan, args.inventory, args.policy)]
        scan, inventory, policy = [json.loads(content) for content in inputs]
        report = assess(scan, inventory, policy, args.image_id, tests_passed=args.package_tests_passed)
        report['input_sha256'] = dict(zip(('raw_scan', 'inventory', 'policy'),
                                         (hashlib.sha256(b).hexdigest() for b in inputs)))
        print(json.dumps(report, indent=2))
        # CI gates on summary.release_gate. A nonzero exit means the assessment
        # itself failed; an incomplete report can never clear a scanner error.
        return 0
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError):
        print('Vulnerability assessment failed: invalid or mismatched evidence.', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
