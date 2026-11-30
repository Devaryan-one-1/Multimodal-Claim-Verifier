# Project status

**30 November 2026 · Production release on hold.** The customer beta workflows are implemented and have local, offline and selected live evidence. Release still depends on a passing scan for the selected image, hosted worker and two-account acceptance, and a cloud recovery drill. The production tracker is the authoritative release record.

## GSD progress

The active roadmap has one planned phase, **Maintainer Onboarding**, covering DOC-01 through DOC-04. The project baseline, seven-file codebase map and onboarding summary already exist. The state records the phase as ready to plan with zero completed plans. The GSD runtime reported no phase artifacts and 0% formal plan progress. That figure measures the documentation milestone. See [done](done.md) for completed application work and scoped validation results. Roadmap · Requirements · State · Onboarding summary

## Verification and release gates

| Workstream | Recorded progress | Open check |
| --- | --- | --- |
| Release image · IMG-01, CI-01 | The SQLite candidate passed upstream regression, fuzz and loaded-library checks in both images. Local container smoke, persistence and fixture restore passed. The cloud image failed Trivy. | Build, test and audit the exact application revision selected for release. Record the image identity and a passing scan. |
| Verification quality · VER-01 to VER-04 | Both runners passed the prepared footnote replay. A live custom-runner retry produced UNKNOWN with both required page citations. Regression cases cover parser and numerical behavior. | Run the live LangGraph case and remaining rollout fixtures, test fresh and older indexes, exercise parser edge cases in the worker, and measure quality on reviewed claims and unseen reports. |
| Hosted acceptance · HOST-01, PRIV-02, UX-01 | The local dashboard and a local worker connected successfully to Supabase. Earlier records cover selected Preview, account and mobile scenarios. | Confirm the chosen host with a running worker and completed job. Verify session recovery, two-account isolation, deletion and retention, feedback, private media, exports and accessibility. |
| Jobs and diagnostics · OPS-02 to OPS-04, PRIV-01, EXP-01 | The local LangGraph worker started against Supabase. Disposable Postgres tests verified eligible retry behavior and rejection of stale checkpoint writes. An updated model-settings check and worker heartbeat passed, with the live LangGraph review still paused for explicit retry in the tracker. | Check live LangGraph results and retry, then verify deadline and alert behavior, diagnostic redaction, capacity, cost, drain and rollback. |
| Cloud recovery · OPS-01 | Local cold backup and container fixture restores passed. | Back up and restore matching cloud database and private objects in isolation. Verify authorization, source pages, vectors, history and decryption, then measure recovery time and data loss window. |
| Maintenance and beta refinements · MAINT-01, UX-02 | The GSD map and beta backlog provide a baseline. | Reconcile older guidance with current source and preserve compatibility when cleaning up legacy code. Deferred UX candidates are listed in [features](features.md#possible-future-work). |

Two recent automated checks have different scopes. The 29 November disposable-Postgres run recorded 817 tests, 814 passes and three opt-in provider skips. The 30 November offline discovery run recorded 818 tests, 813 passes, three provider skips and two PostgreSQL integration skips. The live custom-runner result is recorded separately. Production verification history

## Evidence and scope

| Evidence | What it establishes |
| --- | --- |
| Source and GSD records | The current implementation and its planning state. This snapshot was checked against the application working tree based on `e235e4e`, which includes local changes. The October GSD map is historical. |
| Retained CI artifact evidence reviewed with REA methodology | The 10 November cloud image inventory reports Debian 13, Python 3.12 and selected installed packages. The 30 November build record reports that Python loaded the expected rebuilt SQLite library in both candidate images and that Trivy failed. These observations apply to those recorded images and checks. [Docker evidence guide](../docs/GITHUB_DOCKER_CHECKS.md) · Production verification history |
| Live and test records | The completed custom-runner case and local Supabase startup are recorded runtime observations. Simulated provider tests and local restore checks establish the narrower scenarios they exercised. Hosted LangGraph completion, final image approval and cloud recovery still need evidence. |

The review covered source, dependency and deployment definitions, test and fixture inventories, Git history, GSD records, beta guides, the production tracker and retained CI evidence. Private workspaces, uploads, backups, credentials and raw execution logs were outside the review. The local Docker daemon was unavailable, so the REA portion used retained observations. No REA binary session or new runtime check was performed for this snapshot.
