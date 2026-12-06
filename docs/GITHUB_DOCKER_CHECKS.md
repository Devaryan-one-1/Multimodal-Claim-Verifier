# Run Docker checks on GitHub

The `Docker checks` workflow runs `deploy/test-docker.ps1` on a fresh GitHub-hosted
Ubuntu runner. Docker Desktop and free space on your C: drive are not required.
It builds the customer cloud image, performs its pip audit and Trivy OS/library
scan, then runs the separate local-image native/UI/regression/persistence/restore
fixtures. An unresolved vulnerability, unavailable scanner or failed test keeps the run red.
Trivy scans all severity levels, including unfixed findings; no ignore file is used.

The customer cloud runtime removes the pip installer after dependency/model setup
and clears setuid/setgid bits from regular files under `/usr` (including mount,
umount and su). Native checks verify that state and compare every installed
distribution with a fresh metadata-based dependency snapshot. The Python audit
runs in its own virtual environment in the audit-only target; it never reinstalls
pip in the shipped release. The separate local/migration image retains pip.
These controls do not repair every underlying OS advisory or clear scan findings.

It uses generated fixture configuration only. No Supabase, OpenRouter, Google or
Docker credentials are needed in GitHub Secrets. It does not upload customer data,
publish container images, run model calls, deploy Vercel or start a live worker.
The seven-day `docker-check-results` artifact contains RESULT/log/SARIF, full Trivy
`image-audit.json`, `image-assessment.json`, and `runtime-inventory.json`. The inventory records package
provenance, selected program permissions/presence, pip's bundled components,
SQLite build flags and the isolated test container's UID/capabilities. It uses
standard library probes and an in-memory SQLite database; it does not import the
app or connect to providers. It does not decide whether an alert is exploitable.
Generated fixture environment files and backup keys are excluded.

Trivy JSON is converted to SARIF with every raw finding retained. The scanner's
`--exit-code 0` separates findings from scanner execution errors; the assessment
then blocks on every unresolved finding, at every severity. Scanner errors,
missing reports, malformed evidence and conversion errors also block release.
The local/migration image remains an informational raw scan and never receives
the cloud image's assessments.

## Reviewed vulnerability assessments

`deploy/vulnerability-assessments.json` enumerates exact package versions and
advisory IDs. The initial review covers 42 High package/advisory pairs: 32 from
util-linux, three SQLite backports, four infocmp findings, two systemd-homed
findings and one Archive::Tar finding. No libacl, lower-severity, new or unknown
advisory is automatically cleared. These are image-specific applicability/fix
assessments, not changes to Debian's vulnerability database.

`deploy/assess_vulnerabilities.py` requires a Debian 13 amd64 cloud image and
matching immutable Docker image IDs in the scan, inventory and invocation. CI
uses the inspected image ID for both scanning and inventory execution. The
separate assessment contains all original findings, individual decisions and
reasons, input hashes, severity counts, and a blocked/passed release decision.
The raw JSON and raw SARIF are never filtered or overwritten.

Backport builders export source/package versions, the reviewed build-script and
patch hashes, and the checksum of the rebuilt shared library. Inventory verifies
that checksum against the installed library. The package regression/audit build
must also pass. The util-linux subdirectory-path review additionally depends on
the existing source-file checksum guards; nsenter absence is checked where the
removed executable cannot be hashed. Program-absence assessments require exact
package provenance and successful absence probes; permission errors, failed
imports for reasons other than the missing module, and unexpected source packages
do not qualify. No assessment relies on CI-only UID or capability restrictions.

Every rule expires on 2027-01-03. Expired reviews, changed versions, changed
patches/build scripts, mismatched library bytes, or missing evidence leave the
finding unresolved. Renew a rule only after reviewing the affected source and
its current build/test evidence. Adding a rule is a security-policy change.
CI container controls still do not establish the eventual hosted runtime's
controls, and a passing assessment alone does not authorize deployment.

## Cloud runtime and CVE-2026-54369

Trixie still ships the affected libacl1. [Debian’s advisory](https://security-tracker.debian.org/tracker/CVE-2026-54369)
discourages cherry-picking the new ABI. [SUSE shipped ACL 2.4.0](https://www.suse.com/support/update/announcement/2026/suse-su-202623726-1/)
and notes that callers have to adopt the new descriptor-based interfaces.
The verifier does not need OS ACL administration. Its cloud release is built
from an empty root with selected installed Trixie packages, the tested
Python environment, the pinned model, and application files. It ships neither
libacl1 nor the OS administration utilities that require it. Builders and the
separate local fixture keep their ordinary Debian environments.

The final build inspects all ELF files (including Python wheel payloads) for
ACL SONAMEs and dynamic dependencies. Missing or renamed libraries cannot be
hidden just by dropping dpkg metadata. The release retains the original dpkg
status records and file lists for its selected packages; CI compares Trivy's
full Debian package IDs to an independently generated build inventory. The
raw scan and all unresolved severities still gate release. If a native
dependency is added, verify the library closure and smoke-test the complete
application; do not add a scanner exception to make a smaller image pass.

## First run

1. Review and commit the latest application/deployment files together with
   `.github/workflows/docker-checks.yml`. The cloud image changes are still local;
   pushing only the workflow would test the older repository version.
2. Push the reviewed branch. The workflow runs automatically on a push, including
   `beta/supabase-storage`. No merge into the default branch is needed for this
   first run.
3. Open the repository's **Actions** tab and select **Docker checks**, then the
   newest run for the pushed commit. Enable Actions if GitHub asks. Do not add real
   customer/provider secrets for these fixture tests.
4. Wait for the final status. Under **Artifacts**, download `docker-check-results`
   and share `RESULT.json` plus the relevant `docker.log` section when it fails.
   Hosted resources also have limits: disk/quota/network/scanner failures are
   unpassed checks, not successful releases.
5. Continue to [Vercel setup](DEPLOY_VERCEL.md) only after the checks pass and the
   separate remote/deployment approval. Hosted app/privacy/reconnect checks and a
   cloud backup/restore drill remain separate.

Once the workflow file is on the repository's default branch, **Run workflow**
can also launch it manually. Before then, a push triggers it; the manual button
may not appear. See [GitHub workflow events](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/manually-run-a-workflow).

Standard hosted runners are free for public repositories; private repositories
use their included/billed Actions allowance. The workflow has a 120-minute job
timeout and does not enable paid larger runners. See
[hosted runner limits](https://docs.github.com/en/actions/reference/runners/github-hosted-runners).

Scanner reference: [Trivy 0.76.2 release](https://github.com/aquasecurity/trivy/releases/tag/v0.76.2)
and [image scanning options](https://trivy.dev/docs/latest/references/configuration/cli/trivy_image/).
