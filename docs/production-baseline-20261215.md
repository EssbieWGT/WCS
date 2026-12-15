# CLIPS production baseline — December 15, 2026

Release: `2026.12.15-stable`, tag `production/2026.12.15`.
Tested development checkpoint: `9bb6ddbbb437f483e7723c26c84035b8e02894db`,
tag `checkpoint/tricare-tested-20261215`. Further enhancements are frozen.

## Production paths and operation

The production collector stays in `C:\Users\wesle\Desktop\Coding Projects\wcs`
on `main`. Do future development in a separate checkout; do not switch this
scheduled checkout to a development branch. The authoritative full article store
is the existing `masterdata/*.csv`; `data/` and `uploads/` contain recent exports
published through GitHub. There is no SQL article database migration.

The installed launcher is `C:\Scripts\run_wcs_scripts.ps1`. It selects
`.local-secrets/tricare-production.json`, whose `work_root` is the actual project
root, not a backup/trial directory. Enabled: original TRICARE plus DHA/MHS Google
feeds, read-only Gmail capture, passive parsing, conservative cross-source identity,
commercial screening, analytical relevance, and the existing sentiment classifier.
No model or classification redesign is included in this deployment.

Gmail libraries are a private copy of the already tested versions under
`criticalmention-local/production/python-libs`. They load inside Gmail processing
only, leaving other clients' Python import environments unchanged. Production has
a separate token file and fresh Gmail state under
`criticalmention-local/production/gmail`. Test article exports are never imported.

The live interface is <https://wcsclips.onrender.com/>. Its editorial files are
downloadable through `/files/` and backed up separately from collector data.
`/uploads/*view.csv` now prefers an existing persistent selection, so packaged
copies cannot replace newer editorial selections after deployment. Raw collected
`/uploads/*.csv` still comes from the normal recent export. Existing selection,
Links, Cards, and morning draft workflows remain in place. No email is sent by
deployment verification.
The morning draft's URL identity helper also retains opaque tracking tokens and
clip fragments rather than normalizing them as publisher URLs.

## Restore points

Keep all original restore points:

- Original production Git state: `649e92d`,
  `rollback/tricare-pre-expansion-20261215`.
- Original local collector checkpoint: `a98288d`,
  `rollback/tricare-local-sources-20261215`.
- Original private backup: `.local-backups/20261215T154852Z/application/`.
- Original standalone source bundle: `.local-backups/source-checkpoint.bundle`.
- Original restoration procedure and rehearsal: [TRICARE expansion guide](tricare-expansion.md).

New verified pre-deployment snapshot:
`.local-backups/20261215T204010Z/` (398 files, 3,022,184,964 bytes).
Its manifest records individual SHA-256 hashes; `tracked-tree.zip` saves the tested
code checkpoint. Transient OS lock files are excluded. The existing batch lock
was held during the snapshot and code switch. Other independent reporting files
are backed up per-file; this is not a cross-process database transaction.

Deployment records: `.local-backups/production-deploy-20261215/`:

- `remote-before/`: 23 live CSVs, including 11 persistent editorial files, with
  SHA-256 manifest. A second immediate pre-push inventory is retained separately.
- `tasks/`: exported original task definitions.
- `installed-launcher-before.ps1`: prior installed launcher.
- `archive-url-baseline.json`: full archive URL inventories for preservation checks.
- `final-tests.log`: complete deployment regression results.
- `stable-runtime/`: private production config/token/libraries and installed
  launcher copy; `stable-code.zip` saves the release's tracked source tree.
- `deployment.json` and the production verification report record exact commits,
  run results, final selection hashes and data-preservation checks.

These backups contain credentials and raw/audit data. Keep them private and outside
Git. Local snapshots are on the same disk; the existing external backup practice
is still needed for protection against disk loss.

## Roll back without losing newer work

First preserve a fresh copy of the **current** archives, exports, pending queues,
raw email, audit databases and the live `/files/` selections. Use the existing
batch lock or wait for the collector to finish before changing runtime code/config.
Windows may require an administrator to disable the two original tasks; do not
assume this agent process can change their task definitions.

For original monitoring behavior, keep the safe transport protections and set in
the active production config:

```json
{
  "feeds_enabled": false,
  "gmail_enabled": false,
  "analytical_relevance": false,
  "commercial_screening": false,
  "target_sentiment": false
}
```

Keep `work_root` pointing at the current live project root. Restart the collector.
This returns to the original feed and relevance behavior while retaining all
articles already collected, newer editorial selections, and passive egress guards.
It bypasses the commercial audit cache; new commercial decisions do not enter the
legacy relevance cache. Previously captured email and audit files can remain for
review. Drain or explicitly review any pending sources created under the expanded
profile; source lists are durable snapshots rather than freshly generated config.

For this stable code baseline, restore application/collector code from
`production/2026.12.15` and the private stable runtime config/launcher. Preserve the
**current** `masterdata/`, `data/`, `uploads/`, `harvested/`, `timestamps/`, production
Gmail/audit state and persistent editorial directory. A tag is a code restore point,
not permission to replace current article data with its older tracked CSV versions.

For an exact historical source restore, rehearse from the original source bundle
and private backup in a **new directory** using the original guide. Overlay current
data and editorial selections rather than reverting them to December 15's backup.
Before putting historical code back online, retain the passive transport protections
or disable retrieval paths that could request vendor/tracking URLs. An exact old
file restore alone does not contain the new egress protections.

Avoid `git reset --hard`, `git clean`, or restoring `data/`/`uploads/` wholesale from
an old tag during a code rollback. If damaged data actually requires restoration,
restore to a separate directory and reconcile by URL while retaining later records
and current editorial category/order choices.

## Tasks and observation period

- `WCS GitHub Update`: existing enabled task, hourly at approximately `:56`,
  `IgnoreNew`; batch and per-client locks prevent overlapping writers.
- `StateSummary`: existing enabled task, daily 08:45 and 15:45 Eastern, unchanged.
- `WCS Critical Mention Trial 20261215`: completed once, now disabled.
- No separate recurring Gmail task: Gmail runs inside the existing TRICARE job.

Current logs remain at `C:\Scripts\pipenv_scripts_log.txt` and
`C:\Scripts\pipenv_launcher_log.txt`, with their `.previous.txt` copies. Each
rotation additionally retains the old logs under
`criticalmention-local/production/run-logs/` for this observation period. They are
not automatically deleted by the existing two-log rotation.
Automatic Git maintenance is paused in this checkout during observation because
it contains approximately 81 GiB of loose historical objects. The prior local Git
config is retained as `git-config-before` in the deployment backup. No history is
deleted or repacked as part of deployment.

Gmail inventory/raw MIME/source observations and duplicate identities:
`criticalmention-local/production/gmail/ingestion.sqlite` and `raw/*.eml`.
Commercial/relevance decisions with full payload and reason:
`masterdata/tricare-screening.sqlite`. Existing rejection CSVs, archive text and
sentiment columns, timestamps, scrape logs and pending queues remain available.
Logs include per-source collection/queue counts, relevance outcomes, exclusions,
retrieval/parser/model failures, elapsed timings and model names. Raw vendor
sentiment remains separate from the existing computed sentiment in article exports.

Create read-only CSV diagnostics with:

```powershell
pipenv run python tools/export_tricare_diagnostics.py
```

Outputs go to a new private `criticalmention-local/production/diagnostics/<UTC>/`
directory: `observations.csv`, `screening.csv`, `messages.csv`, `summary.json`.
They retain source/canonical/original links, duplicate evidence, exclusions and
reasons, delivered text, classified archive text, retrieval flags and sentiment
where available. No article or tracking resource is fetched by this export.

## Limits to observe

The existing Python 3.9 runtime still works with the pinned private Gmail library
copy, but Google emits support-lifecycle warnings. Runtime upgrades are deferred
under the requested freeze. OAuth consent/test-app refresh-token policies may
require reauthorization; Gmail failures are logged and do not stop Google Alerts.
The dedicated read-only token was refreshed/verified before deployment.

Date Collected is retained as such when publication time is not supplied. It is
not publication-date evidence for cross-source matching. Conservative matching
can retain duplicates. Short/unknown formats and uncertain model decisions remain
held/pending for review. Broadcast tracking links remain manual editorial links;
no clip media or remote email assets are fetched. Report drafting remains subject
to existing editorial selection and review.
