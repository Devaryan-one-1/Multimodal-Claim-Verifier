# Docker release vulnerabilities to fix

**Release remains blocked.** The ncurses security candidate passed the runtime checks in both images. Its cloud image still fails the clean-scan gate. [ncurses verification and scans](#ncurses-executable-removal)

On 30 November 2026 the Linux workflow verified SQLite candidate `3ba6573`. The Python dependency audit, native runtime checks, worker, persistence and fixture restore passed. Trivy reported **220 package findings across 100 advisory IDs**, including 49 high, 78 medium, 80 low and 13 unknown. None were critical. The cloud image ID was `sha256:7561a317639705ad5e8bd2a531c1cab0164818d8622b7636d95da35c1cb4960f`. [SQLite verification and scan](https://github.com/Devaryan-one-1/Multimodal-Claim-Verifier/actions/runs/46412944902) · [Earlier OpenSSL and util-linux run](https://github.com/Devaryan-one-1/Multimodal-Claim-Verifier/actions/runs/46182255963)

| Priority | Implemented in the customer image | Evidence and outstanding work |
| --- | --- | --- |
| OpenSSL | Backported the two upstream 3.5 QUIC fixes onto Debian's installed source, verified the patch hashes at build time, built the Debian binary packages, and retained the local version suffix. | The image inventory records `3.5.9-1~deb13u1+verifier1` for libssl3t64, openssl and openssl-provider-legacy. A certificate-verified local TLS handshake passed as the runtime user. Trivy still reports both IDs against all three packages. Adopt the signed Trixie update when available and rescan. The backport covers the Debian packages. Libraries bundled inside wheels have their own update paths. [Upstream stream fix](https://github.com/openssl/openssl/commit/f3acb0a3328046741479482c51cec815839e1b05) · [Upstream connection fix](https://github.com/openssl/openssl/commit/734c6cd7444bdbf589bfec917e47598c1b21ddd3) |
| util-linux | Purged the unused mount package and excluded nsenter from the essential util-linux package in the customer image. | The image inventory confirms mount, umount and nsenter are absent. Eight remaining Debian binary packages are flagged for each of the four listed IDs. Keep the runtime non-root and test any distribution update that addresses the underlying libraries. [Debian util-linux tracker](https://security-tracker.debian.org/tracker/source-package/util-linux) |

## util-linux on the Preview candidate

The 2 December cloud scan of `d656724` assigned each of four high advisories to the same eight Debian binary packages. Those packages share source version `2.41.5-0+deb13u1`. The count was 32 package findings. [Exact scan artifact](https://github.com/Devaryan-one-1/Multimodal-Claim-Verifier/actions/runs/46926458813/artifacts/15633986706)

| Debian binary packages | Purpose |
| --- | --- |
| `util-linux`, `bsdutils`, `login` | Core system and namespace utilities, basic command-line tools, and login programs |
| `libmount1`, `libblkid1` | Mount operations and block-device identification |
| `libuuid1`, `libsmartcols1`, `liblastlog2-2` | UUID handling, terminal table formatting, and last-login records |

| Advisory | Candidate treatment |
| --- | --- |
| CVE-2026-76642 | Backport the upstream check that skips post-mount hooks after an external mount helper fails. |
| CVE-2026-78408 | Apply the upstream close-on-exec changes and explicitly close both cgroup descriptors after use. [Follow-up fix](https://github.com/util-linux/util-linux/commit/286dd3ff41526b582ef48830de239dffbaa61f90) |
| CVE-2026-78410 | Retain Debian's restricted path canonicalization and add the upstream changes that pin the authorized source before privileged use. [2.41.6 release notes](https://www.kernel.org/pub/linux/utils/util-linux/v2.41/v2.41.6-ReleaseNotes) |
| CVE-2026-78409 | Upstream identifies the affected detached-tree subdirectory path in 2.42 and later. Inspection of the pinned Trixie source found no subdirectory fast path in `hook_mount.c`. The older subdirectory hook checks for restricted targets. The builder checks the SHA-256 of both reviewed files. Debian still lists the Trixie source as vulnerable. [Upstream advisory](https://github.com/util-linux/util-linux/security/advisories/GHSA-8f2p-47x3-43mv) · [Debian tracker](https://security-tracker.debian.org/tracker/CVE-2026-78409) |

The shared Docker runtime on verification branch `verify/util-linux-20261203` installs the rebuilt Debian packages. The build checks each binary package's installed version and source version and verifies the installed libmount hash against the package payload. The cloud target retains its removal of `mount`, `umount` and `nsenter`. Candidate `b870fd8` passed local source-patch checks and all 13 Preview deployment tests. Linux build and exact-image results are tracked separately. [Candidate CI](https://github.com/Devaryan-one-1/Multimodal-Claim-Verifier/actions/runs/47110934199)

The first Linux builds stopped at an undeclared path-resolution flag in the idmap hook. Candidate `7001d9e` includes the stable-branch header and build-guard fixes, the corrected symlink-resolution flag, and the upstream 2.41 descriptor-close patch. [Compiler log](https://github.com/Devaryan-one-1/Multimodal-Claim-Verifier/actions/runs/47141434265) · [Stable-branch flag correction](https://github.com/util-linux/util-linux/commit/ba905a1874959c70fd706aa7d49df61076864e0a)

### Verified on 3 December

Candidate `ae19956` installed the rebuilt packages into both images. The cloud inventory records all eight packages with source version `2.41.5-0+deb13u1+verifier1`. The installed libmount SHA-256 matched the packaged shared library. The upstream harness reported zero unexpected failures across 337 test scripts, including environment-dependent skips. The log records Docker skips for setarch and three network-oriented lsfd tests. The Python dependency audit, worker startup, fixture persistence and isolated restore passed. [Linux verification](https://github.com/Devaryan-one-1/Multimodal-Claim-Verifier/actions/runs/47155096357)

| Trivy result | Image ID | Findings |
| --- | --- | --- |
| Cloud | `sha256:d76df74557574cc67e6c4c85129f9e37445149e4bdb8a0c5bb0fcf2cf6ececa1` | 223 total, 49 high, zero critical. Eight packages for each of the four util-linux IDs produced 32 high entries. |
| Local | `sha256:1f996168cbbb0f39ee11755b2ca29065c5c590d001dc57201edf90bd0d05e679` | 236 total, 56 high, two critical. The additional mount package produced four more util-linux entries for a total of 36. |

Trivy listed no fixed version for these four IDs. Keep the clean-scan gate open and adopt a recognized signed Trixie update once verified. [Exact image reports](https://github.com/Devaryan-one-1/Multimodal-Claim-Verifier/actions/runs/47155096357/artifacts/15753783774)

## SQLite 3.46.1 backport

The customer and local images share the same SQLite package. The builder gets the exact source version of the installed Trixie library through Debian's signed package indexes, applies the three changes below and builds `libsqlite3-0` with Debian's production flags. The `+verifier1` suffix identifies the local rebuild. [Builder](../deploy/build-sqlite.sh) · [Image stages](../Dockerfile)

| Advisory | Change to the SQLite library |
| --- | --- |
| CVE-2026-119373 | FTS5 reserves sufficient space when merging row-ID lists and uses unsigned arithmetic for the encoded differences. [Upstream fix](https://github.com/sqlite/sqlite/commit/e1c9934f9f11a499029abb020ea715a08970da80) |
| CVE-2026-119374 | FTS5 retains the original page bound while rewriting the footer and rejects a key offset outside that bound. The backport uses 3.46.1's corruption-reporting API. [Upstream fix](https://github.com/sqlite/sqlite/commit/d9de6eedbe918c074c7556400fa21df5960704d9) |
| CVE-2026-119379 | Changeset application refreshes its per-table state whenever the iterator starts a table block, including a repeated table name. [Upstream fix](https://github.com/sqlite/sqlite/commit/64459c87cc702d600704fb77ee40ca1782398a52) |

The builder checks the generated FTS5 C and native object files, then hashes the stripped shared library extracted from the built package. The common image verifies that SHA-256 at installation. Each final image opens SQLite through Python and checks the mapped library path, binary hash, runtime version and FTS5/session feature flags. SQLite's upstream Tcl and fuzz suites exercise the patched sources in a separate non-root test build. [Image smoke check](../deploy/container_smoke.py)

### Verified patch and runtime evidence

Candidate `3ba657337e0cd412e27bbff12f59f8b4e7bdd06f` built `libsqlite3-0` version `3.46.1-7+deb13u2+verifier1`. The upstream Tcl regression run completed **386,934 checks with zero errors**. The fuzz corpus completed **46,388 checks with zero errors**. Python in both images loaded `/usr/lib/x86_64-linux-gnu/libsqlite3.so.0.8.6` with SHA-256 `82bd4a9fb6764eca488c64ea17aed8a7fc05d442f1570f0760ae3f097ab9b6b5`, identical to the packaged library. Both reported SQLite 3.46.1 with FTS5 and SESSION enabled. The local image ID was `sha256:a865a8ce267d18ee697d57a490d1a9ebe20a18ab0621d9045e7b62dfe9ea7fae`. [Build log and runtime inventory](https://github.com/Devaryan-one-1/Multimodal-Claim-Verifier/actions/runs/46412944902)

The web and worker health checks, local Chroma round trip, SQLite persistence across container recreation, cold backup, manifest verification and isolated restore passed. These were fixture checks on the temporary verification branch. [Workflow results](https://github.com/Devaryan-one-1/Multimodal-Claim-Verifier/actions/runs/46412944902)

### Trivy result for the release image

The scan identified the installed custom package version and still reported **all three SQLite advisory IDs** against that package. Each entry had an empty fixed-version field. The clean-scan gate failed. Track Debian's Trixie package updates and rerun the scan on the exact candidate selected for release. [Scan JSON and SARIF](https://github.com/Devaryan-one-1/Multimodal-Claim-Verifier/actions/runs/46412944902)

## ncurses executable removal

The shared runtime deletes the inherited `/usr/bin/infocmp` and configures dpkg to exclude that path on subsequent package installs. The previous cloud inventory contained the executable. The only direct use found in application, script and deployment sources was the inventory probe. [Dockerfile](../Dockerfile) · [Smoke checks](../deploy/container_smoke.py)

On 30 November the smoke tests on candidate `bc8a429` confirmed the executable was absent from its package path and from `PATH` in both final images. Python read 256-color and cursor-addressing capabilities. The local Streamlit UI, worker startup, persistence across recreation, cold backup and isolated restore passed. The Python dependency audit passed. [Hosted workflow](https://github.com/Devaryan-one-1/Multimodal-Claim-Verifier/actions/runs/46501032422)

The 1 December rebuild at `9e8afba` moved the Linux-specific Python import into the smoke entry point. All 12 Windows deployment tests passed. Both rebuilt Linux images passed the ncurses and SQLite checks, and the fixture UI, worker, persistence and restore checks passed again. The cloud Python audit passed. The workflow failed its cloud image scan. The following counts come from the two final Trivy JSON reports. [Final run](https://github.com/Devaryan-one-1/Multimodal-Claim-Verifier/actions/runs/46635630425) · [Final artifact](https://github.com/Devaryan-one-1/Multimodal-Claim-Verifier/actions/runs/46635630425/artifacts/15484010636)

| Image ID scanned on 1 December | Package findings | Distinct IDs | Critical | High | Medium | Low | Unknown |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Cloud `sha256:a7ab062acd990383a730f02e237b868f87f0a35da3d69dadd9155b3f4c3a665a` | 220 | 100 | 0 | 49 | 79 | 83 | 9 |
| Local fixture `sha256:e5474629ca96363230074c2ac15b138b6f30acbafa71574588632208309c96ea` | 233 | 107 | 2 | 56 | 81 | 85 | 9 |

Trivy reported CVE-2025-69720 against `libncursesw6`, `libtinfo6`, `ncurses-base` and `ncurses-bin` at `6.5+20250216-2` in both images. Removal addresses the affected executable. A recognized Debian fix and a clean scan remain outstanding. The two critical findings in the local fixture image were CVE-2026-45829 and CVE-2026-45833 against `chromadb 1.5.9`. The cloud smoke check confirmed that Chroma was absent. The local report is informational. [Final scan reports](https://github.com/Devaryan-one-1/Multimodal-Claim-Verifier/actions/runs/46635630425/artifacts/15484010636) · [Debian advisory](https://security-tracker.debian.org/tracker/CVE-2025-69720)

## libacl and local Chroma exposure review

**libacl (CVE-2026-54369).** Both final Trivy reports for `9e8afba` list `libacl1 2.3.2-2+b1`. Of the 86 Debian packages in the cloud inventory, 82 matched official amd64 or architecture-independent packages by version. Static inspection of those checksum-verified packages found seven executables that directly require `libacl.so.1`: `cp`, `install`, `mv`, `sed`, `tar`, `useradd` and `usermod`. The four project-rebuilt SQLite/OpenSSL packages and Python wheel binaries were outside that binary check. The cloud runtime inventory confirmed UID/GID 10001, empty effective and bounding capability sets, no-new-privileges enabled, and absent `getfacl` and `setfacl`. [Image inventory and scans](https://github.com/Devaryan-one-1/Multimodal-Claim-Verifier/actions/runs/46635630425/artifacts/15484010636)

The upload handler uses a generated document ID for the path and treats the submitted filename as display text. The worker launches its Python child under the same identity. The local Linux backup/restore path uses Python file operations and SQLite, and the supplied Compose tools profile runs it as UID 10001 with all capabilities dropped. The review found no privileged ACL operation on a customer-controlled path in these flows. Host-side backup agents and the eventual hosted worker's privileges remain unverified. Keep the finding open for the signed Trixie update and a fresh image scan. [Upload handler](../app/backend/storage/store.py) · [Worker](../app/pilot_worker.py) · [Backup helper](../scripts/backup_restore.py) · [Compose](../deploy/compose.yaml) · [Debian tracker](https://security-tracker.debian.org/tracker/CVE-2026-54369)

**Chroma (CVE-2026-45829 and CVE-2026-45833).** The local app opens an embedded `PersistentClient`. Its collection name derives from operator-configured embedding settings, and upserts and queries supply computed vectors. The customer UI exposes no Chroma collection configuration, model repository or remote-code option. The entry point starts Streamlit or the worker, Compose publishes no Chroma service, and Caddy forwards to Streamlit. In a temporary Windows fixture using the app's collection helper and Chroma 1.5.9, a synthetic vector round trip passed. The fixture process had zero listening TCP sockets after the query. The previous Linux image smoke verified local vector persistence and cloud Chroma absence. Keep the local findings open until a fixed release passes compatibility checks for existing indexes and a rescan. [Collection helper](../app/backend/retrieval/embeddings.py) · [Entry point](../deploy/entrypoint.py) · [Proxy](../deploy/Caddyfile) · [Collection creation advisory](https://github.com/advisories/GHSA-f4j7-r4q5-qw2c) · [Collection update advisory](https://github.com/advisories/GHSA-36p7-vc44-83pf)

### Worker and backup permissions checked on 3 December

At 19:46 UTC, the authenticated Vercel CLI listed zero production daemons and zero daemon instances for `multimodal-claim-verifier`. The project's production target reported `ERROR`. The checked configuration requests zero Dublin worker instances. There was no Vercel worker process on which to inspect UID, capabilities, or mounted paths. The Windows host had no Python process matching the worker entry point, no project-matched backup script process, and no matching scheduled task or service. Its selected Docker engine was unavailable. The earlier Preview worker heartbeat remains a historical observation. [Vercel project](https://vercel.com/devaryan-one-1s-projects/multimodal-claim-verifier) · [Worker configuration](https://github.com/Devaryan-one-1/Multimodal-Claim-Verifier/blob/ae19956/vercel.json)

In CI, cloud image `ae19956` ran the inventory probe with UID/GID 10001, zero permitted, effective and bounding capabilities, and `NoNewPrivs=1`. The CI command explicitly sets these controls. The local Compose worker and backup service specify the same identity, dropped capabilities and a read-only root filesystem. Both can write the customer-data volume. The backup service also mounts archive and key destinations and runs without networking. The backup helper rejects cloud mode. [CI evidence](https://github.com/Devaryan-one-1/Multimodal-Claim-Verifier/actions/runs/47155096357/artifacts/15753783774) · [Compose configuration](https://github.com/Devaryan-one-1/Multimodal-Claim-Verifier/blob/ae19956/deploy/compose.yaml)

The supplied host backup unit is a template. It specifies `User=claim-verifier` and invokes Docker Compose. Checking an installed host requires the actual service account, Docker socket privileges, and mounts that overlap customer-writable data. A non-root account with control of a rootful Docker daemon can still act with host privileges. No separately deployed backup host was identified in this check. Keep this part of CVE-2026-54369 open until the host is identified and inspected, or the operator confirms there is no such agent. [Backup unit](https://github.com/Devaryan-one-1/Multimodal-Claim-Verifier/blob/ae19956/deploy/systemd/claim-verifier-backup.service)

## Baseline on 27 November

Trivy found 99 distinct Debian advisories in the Python 3.12 Trixie release image. All 222 package findings were also present in the base image. The scan listed no fixed Debian version for any finding. The Python package scan returned zero findings. This earlier run used its own advisory database. [Base and release comparison](https://github.com/Devaryan-one-1/Multimodal-Claim-Verifier/actions/runs/46053557489)

| Trivy severity | Distinct advisories | Package findings |
|---|---:|---:|
| Critical | 0 | 0 |
| High | 13 | 53 |
| Medium | 36 | 79 |
| Low | 39 | 77 |
| Unknown | 11 | 13 |
| **Total** | **99** | **222** |

One advisory can apply to several Debian binary packages built from the same source. This matters most for `util-linux`, where four high advisories produced 36 package findings.

## High-severity advisories

Start with SQLite and OpenSSL. The worker smoke test loaded both libraries. Whether a PDF upload, claim review, or provider connection reaches the affected features remains unverified. The other rows identify tools and features to check against the shipped image and the worker's permissions. [Package and runtime experiment](https://github.com/Devaryan-one-1/Multimodal-Claim-Verifier/actions/runs/46083696679)

| Component | Advisories and reported impact | What to check for this verifier |
|---|---|---|
| SQLite | CVE-2026-119373 and CVE-2026-119374 affect FTS5 full-text indexes. CVE-2026-119379 affects session changeset processing. The advisories describe memory corruption, including crashes and possible code execution. | Check the shipped SQLite build options and whether any worker path uses FTS5, accepts a SQLite database from a user, or applies externally supplied changesets. |
| OpenSSL | CVE-2026-107494 and CVE-2026-124709 describe memory exhaustion in QUIC connection and stream handling. | Check whether the web or worker process uses OpenSSL's QUIC implementation for any connection. The existing TLS smoke test establishes that the trust store loads. |
| util-linux | CVE-2026-76642 affects privileged mount hooks. CVE-2026-78408 affects cgroup permissions in `nsenter`. CVE-2026-78409 and CVE-2026-78410 affect mount path handling. | Check which affected commands are installed and callable, along with their privileges and mount configuration on the deployed host. |
| ncurses | CVE-2025-69720 affects the `infocmp` terminal-description utility. [Debian advisory](https://security-tracker.debian.org/tracker/CVE-2025-69720) | Both security candidate images verified executable removal and working terminfo. Trivy still flags four Debian packages per image. [Runtime and scan evidence](#ncurses-executable-removal) |
| libacl | CVE-2026-54369 affects pathname handling in access-control operations and can allow local privilege escalation through a privileged caller. | Seven linked Debian programs identified. The reviewed upload, worker and local restore paths showed no privileged caller. Check hosted and operator-side consumers and track the Trixie point release. [Exposure review](#libacl-and-local-chroma-exposure-review) |
| systemd | CVE-2026-16742 concerns home-record handling by `systemd-homed`. | On cloud candidate `ae19956`, the executable was absent at both `/usr/lib/systemd/systemd-homed` and `/lib/systemd/systemd-homed`. Trivy retained two high findings against `libsystemd0` and `libudev1`, both `257.13-1~deb13u1`. Recheck the executable inventory when the image changes. [Image inventory and scan](https://github.com/Devaryan-one-1/Multimodal-Claim-Verifier/actions/runs/47155096357/artifacts/15753783774) |
| Perl | CVE-2026-9538 concerns memory exhaustion while `Archive::Tar` reads an archive. | On the same cloud image, Perl was installed, but its module-load check specifically reported `Archive::Tar` missing. The release application and scripts contained no explicit reference to this module. Trivy retained one high finding against `perl-base` version `5.40.1-6+deb13u1`. Recheck the module on subsequent images. [Image inventory and scan](https://github.com/Devaryan-one-1/Multimodal-Claim-Verifier/actions/runs/47155096357/artifacts/15753783774) |

## Remediation and verification

1. **Keep Trixie as the baseline.** The tested Bookworm release increased the findings from 222 to 374 and introduced two critical findings under the same scanner database. [Base-image experiment](https://github.com/Devaryan-one-1/Multimodal-Claim-Verifier/actions/runs/46053557489)
2. **Track patched package versions.** When a Debian update or candidate runtime becomes available, rebuild the release and compare its package versions and advisory IDs with the baseline using the same Trivy database. Record the image digest and scan date.
3. **Verify each claimed reduction.** Removing `mount` in an experimental image reduced package findings from 222 to 216 and high findings from 53 to 49. All 99 advisory IDs remained, including all 13 high IDs. The candidate passed the offline worker and native-library checks. [Package-removal results](https://github.com/Devaryan-one-1/Multimodal-Claim-Verifier/actions/runs/46083696679)
4. **Run the existing release check on the exact candidate.** It requires a clean image scan and passing runtime checks, including PDF processing, database access, encryption, worker startup, and restore. Record any feature shown to be unreachable separately from a patched or removed advisory. The last regular run passed the restore check and remained blocked by the image scan. [Docker check](https://github.com/Devaryan-one-1/Multimodal-Claim-Verifier/actions/runs/46083696694) · [Repository runbook](GITHUB_DOCKER_CHECKS.md)
