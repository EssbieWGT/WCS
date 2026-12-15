# TRICARE expansion — development handoff, December 15, 2026

**Historical development handoff:** the initial status below is retained for the
rollback record. Production activation is documented in the
[stable production runbook](production-baseline-20261215.md).

This is an opt-in development implementation. Production collection is not enabled.
All existing feeds, CSV columns, templates, UI, report selection and other client
collectors remain compatible. **Gmail authorization and the real Critical Mention
parser are pending.** The mailbox contains the only representative emails; no OAuth
client or token was supplied. Synthetic layout fixtures do not validate the vendor's
format. Do not set `parser_verified` until actual as-it-happens alerts are inspected.

## Architecture and least invasive plan

Flask (`app.py`) reads `uploads/*.csv` for editorial review. `getFunc.process_csv`
maintains full `masterdata/*.csv` archives and recent `data/` and `uploads/` exports.
The fixed 17-column format deliberately drops extra fields. There is no existing
SQL article database. Report builders and templates provide the existing morning
selection/draft workflow. Unselected articles remain in the archive; the recent
export normally covers three days. A three-day export is not a deletion policy.

`run_wcs_scripts.ps1` invokes Pipenv and `run_scripts.py`, which runs collectors
sequentially, bounds deadlines and continues after failures. `resumable_updates.py`
and `UpdateQueue` durably checkpoint feeds, relevance decisions, browser extraction,
sentiment and export recovery. OS locks prevent competing queue writers. The
installed launcher is `C:\Scripts\run_wcs_scripts.ps1`. Task `\WCS GitHub Update`
has an hourly repetition and start boundary `2025-02-21T21:55:59`, with
`IgnoreNew` for concurrent task instances. The README's minute-59 statement was
not the actual task definition. Neither the installed launcher nor task changed.

The original TRICARE feed uses `qwen3:8b` relevance, Playwright/newspaper extraction,
and sentiment in -1/0/1. Feed failures are skipped until another hourly collection.
Rejected links are cached for 30 days. Existing deduplication is by exact URL.
The original relevance prompt covers DHA/MHS but imposes urgent editorial priorities.

Implementation order:

1. Back up data/configuration and checkpoint the previously ignored collectors.
2. Add two feeds behind a private config; use the same queue, client and exports.
3. Capture Gmail raw MIME with read-only OAuth and durable IDs, independently of parsing.
4. Inspect actual alert bodies, sender, authenticated headers, link destinations,
   date/time zones, mention boundaries and optional fields. Build and test a parser
   profile from several online/broadcast/short/multiple-mention examples.
5. Exercise ingestion against copied data, review classifications and duplicate
   behavior, then obtain approval before enabling the production config.

## Rollback and backup

Initial tracked state: `649e92d`, tag `rollback/tricare-pre-expansion-20261215`.
Local source checkpoint: `a98288d`, tag `rollback/tricare-local-sources-20261215`.
Development branch: `dev/tricare-dha-mhs-criticalmention`.
The initial Git working tree was clean, but `scripts/` was ignored. The source
checkpoint explicitly includes local Python/PowerShell collectors so these can be
recovered without relying on an old Git history. No `.env`, tokens or collected
articles were added by this implementation. The existing repository already tracks
article exports; private raw emails and metadata are excluded separately.

Private file snapshot: `.local-backups/20261215T154852Z/application/`.
`manifest.json` and `FILES-VERIFIED.txt` record 231 verified files (2,965,927,641 bytes).
Each copied file was checked against its source with SHA-256. This includes `.env`,
all CSV archives/rejects/exports, pending queues, development settings, source,
templates and report files. Incomplete `.tmp` writes, Python caches, virtualenvs and
`.git` were excluded. It is a per-file consistent snapshot taken while collection
was not stopped, not a transaction across every client. The full TRICARE archive
and queues were copied before functionality changes. Never put this backup online.
An actual restore rehearsal into `.local-backups/restore-rehearsal` copied all 231
files and verified every restored SHA-256 hash. Repeat safely into a new directory
with `python tools/verify_wcs_backup.py .local-backups/20261215T154852Z --restore-to NEW_DIRECTORY`.

`.local-backups/source-checkpoint.bundle` is a verified, standalone Git backup of
the complete tracked pre-upgrade application tree, including the newly checkpointed
collector sources. Its single root commit is `a96e0601`; original history is deliberately
omitted because the working repository contains 81.48 GiB of loose historical objects.
All original history and rollback tags remain in the working repository. Clone the
bundle with `git clone -b backup/tricare-snapshot-20261215 .local-backups/source-checkpoint.bundle NEW_DIRECTORY`,
then overlay the private file snapshot to recover ignored data and settings. This
snapshot branch is for restoration, not merging back into main. New utility backups
save `HEAD` as `tracked-tree.zip` alongside verified local files rather than packing
the entire history. All backups are on the same local drive; copy the private backup
to your normal protected backup storage for drive-loss recovery.

Environment records are in `.local-backups/python-packages.txt`,
`.local-backups/installed-run_wcs_scripts.ps1` and `.local-backups/tasks/*.xml`.
The WCS task is a separate UTF-16 XML suitable for Task Scheduler import. The combined
`scheduled-tasks.xml` is only an inventory, not a single importable XML document.
Pipenv resolves to `C:\Users\wesle\.virtualenvs\wcs-lIfGv41z` using Python 3.9.13;
the system Python is 3.10.1, despite Pipfile requesting 3.10.1. The package freeze is
the accurate inventory for restoration. Installed browser binaries and Ollama models
remain on the machine and can be reinstalled; they were inventoried, not duplicated.

For a configuration-only rollback, remove `WCS_TRICARE_CONFIG` from the launcher
environment, drain any queue using its original output settings, and restore the
source checkpoint as described below if exact old behavior is required. Data already
ingested stays intact. No SQL article migration is needed. The optional sidecar has
four additive tables (`messages`, `mentions`, `observations`, `identities`); disabling
the config makes it unused. Keep it for audit rather than deleting it.

For full recovery, first disable `WCS GitHub Update` in Task Scheduler and wait for
its current run to finish. Preserve the current checkout/data in a separate directory.
Restore to a NEW directory, for example `C:\WCS-restore-20261215`, to avoid overwriting
the only copy of newer data. Copy the snapshot there, including hidden files:

```powershell
$snapshot = 'C:\Users\wesle\Desktop\Coding Projects\wcs\.local-backups\20261215T154852Z'
$restore = 'C:\WCS-restore-20261215'
New-Item -ItemType Directory -Path $restore -ErrorAction Stop
Get-ChildItem -LiteralPath "$snapshot\application" -Force |
    Copy-Item -Destination $restore -Recurse -Force
$manifest = Get-Content -LiteralPath "$snapshot\manifest.json" -Raw | ConvertFrom-Json
foreach ($entry in $manifest) {
    $actual = (Get-FileHash -LiteralPath (Join-Path $restore $entry.path) -Algorithm SHA256).Hash
    if ($actual -ne $entry.sha256) { throw "Restore mismatch: $($entry.path)" }
}
```

This verifies all restored application/data files. To recover just the original
collector code in the existing repository, after saving current work, use
`git restore --source rollback/tricare-local-sources-20261215 -- scripts`.
That does not restore data; use the file snapshot for data/configuration. Avoid
`git reset --hard` and `git clean` for rollback because ignored data is essential.
Recreate an environment from the recorded freeze, reinstall Playwright's Chromium
if needed, and restore the installed launcher from its saved copy only if changed.
Point a copied launcher at the restore directory and test without the Git publication
step. Re-enable the original task only after confirming recovered data and reports.
Import the saved task XML only if the task itself was changed or lost; account
credentials may need re-entry through Task Scheduler. The task was not modified here.

## Gmail setup and representative-email inspection

The current authorization trial has a verified copy of all four TRICARE CSV files
under `.local-backups/gmail-baseline-20261215T160805Z`, an isolated `state_dir` at
`criticalmention-local/gmail-baseline`, and a private config at `.local-secrets/tricare-dev.json`.
Optional Gmail libraries are installed only in `.local-backups/gmail-python`; the
existing production environment was not changed. Run `powershell -ExecutionPolicy
Bypass -File tools/gmail_dev.ps1 authorize` to authorize using those private libraries.
Use the same launcher with `capture` or `inspect` afterward. The helper restores
`PYTHONPATH` on exit and never sets the production collection config. Skip the general
dependency installation and config-copy steps below for this prepared trial.

The browser suggests the dedicated mailbox and waits up to five minutes. Only
read-only Gmail access is requested. The token is saved after checking the mailbox
identity and granted scope; signing into the wrong account does not save its token.
At preparation time, the Cloud Desktop client JSON was still awaited; no real emails
had been retrieved or classified. Two new mocked authorization tests passed alongside
the 18 existing ingestion tests. Real OAuth validation is a separate pending check.

The Desktop client has since been supplied and validated as an installed-app client.
The initial agent-launched authorization expired without a callback; no Gmail token
was saved. If no browser opens from the agent session, run
`powershell -ExecutionPolicy Bypass -File .\tools\gmail_dev.ps1 authorize`
from your VS Code terminal. Use the fresh link it prints, not an expired link from
chat. Complete consent within five minutes. Report the exact Google error text if
consent fails; do not paste a token or the callback URL containing its code.

For isolated UI checks, `app.py` accepts optional `WCS_UPLOAD_FOLDER` and
`WCS_PERSISTENT_UPLOAD_FOLDER` paths. Defaults preserve current deployment locations.
The selection/upload and Links/Cards routes were exercised against private test
files. Real Critical Mention interface validation still requires authorized mail.

Follow [Google's Gmail Python quickstart](https://developers.google.com/workspace/gmail/api/quickstart/python)
for the Cloud console flow, adapting the audience for this consumer Gmail account:

1. Create/select a Google Cloud project and enable Gmail API.
2. Configure Google Auth Platform branding/contact info. Use External audience for
   the consumer Gmail account, with `WCSClipsMailbox@gmail.com` as a test user.
3. Configure only `https://www.googleapis.com/auth/gmail.readonly` in Data Access.
4. Create an OAuth client of type Desktop app. Save the downloaded client JSON as
   `.local-secrets/credentials-gmail.json`. Do not share credentials in chat or Git.
5. Install the optional dependencies in a local ingestion environment:
   `pipenv run python -m pip install -r requirements-gmail.txt`.
   The installed environment is Python 3.9; pip must resolve compatible releases.
   Google's current quickstart targets Python 3.10.7+, so use a separate newer local
   environment if current library support requires it. Do not replace Flask's
   environment during the ingestion trial.
6. Copy the example config to `.local-secrets/tricare-dev.json`, retain its isolated
   `work_root`, and leave sender/parser verification unset.
7. Run the following from the project directory, signing into the dedicated mailbox:

```powershell
pipenv run python scripts/criticalmention.py authorize --config .local-secrets/tricare-dev.json
pipenv run python scripts/criticalmention.py capture --config .local-secrets/tricare-dev.json
pipenv run python scripts/criticalmention.py inspect --config .local-secrets/tricare-dev.json
```

Authorization uses a local loopback browser flow, saves a refresh token privately,
and checks the account with `getProfile`. Unattended collection never opens a browser.
OAuth refresh tokens for an External app in Testing generally expire after seven
days for this scope; plan the appropriate publishing/verification status before
unattended use. See [Google's token-expiration rules](https://developers.google.com/identity/protocols/oauth2).

Raw email bodies stay in `state_dir/raw/*.eml`, with SHA-256 hashes and Gmail IDs in
`ingestion.sqlite`. Use `inspect` to locate representative samples. Verify the
actual sender and Gmail authentication results before setting `expected_sender`;
matching the From address alone is not cryptographic sender authentication. No
sender address or selector has been guessed. Locally retained bodies, transcripts
and audience/value information should have access restricted to the collection
account and follow your Critical Mention license/data-retention requirements.
The module never deletes, labels, marks read, moves or sends email.

The pending parser adapter accepts `mention_selector` and `fields` mapping field
names to `{ "selector": "CSS selector", "attribute": "optional attribute" }`.
Field names include title, outlet, published, url, description, text, transcript,
media_type, program, station, market, audience, publicity_value and clip_id.
Arbitrary extra fields remain in the sidecar. No production selector profile is
provided because the actual format has not been inspected. Time values must carry
explicit time zones; add any vendor-specific date handling only after inspection.
Plain-text-only alerts, zero matching blocks, missing required fields, unknown
sender and partial extraction fail closed. Full raw content remains available.
After validation, set `parser_verified` and add real, sanitized regression fixtures.

## Isolated trial and hourly enablement

Copy all three TRICARE CSVs and the reject file into matching subdirectories of
`.local-backups/expansion-test` and create its `timestamps` directory. Use a separate
`state_dir` for the trial. Do not copy a live unfinished queue with different output
settings; drain or test its saved outputs separately. A fresh queue contains only
new work and does not reclassify historical archive records.

```powershell
$env:WCS_TRICARE_CONFIG = (Resolve-Path .local-secrets/tricare-dev.json).Path
pipenv run python scripts/tricare.py
Remove-Item Env:WCS_TRICARE_CONFIG
```

`feeds_enabled` adds MHS and DHA after the original TRICARE feed. `gmail_enabled`
adds Gmail last; errors do not prevent feed collection or processing. `analytical_relevance`
relaxes urgency for NEW work only; `target_sentiment` is an independent optional
prompt using transcript/body text and strict -1/0/1 output. All flags default off
without a config. Existing historical rejects are not retrospectively reclassified.
Keep config paths and output settings stable while a queue is pending.

After real parser tests, review of copied exports, and explicit production approval:
create a private production config with `work_root` equal to the repository's
absolute root, a separate private production `state_dir`, and the reviewed flags.
In a reviewed launcher copy, set `$env:WCS_TRICARE_CONFIG` immediately before invoking
Pipenv. The existing once-per-hour task will collect both sources under the same
batch/queue lock; no second task is needed. Install that launcher only after approval.
The Gmail-specific lock also blocks simultaneous standalone captures. The existing
batch deadline/process isolation bounds hung Gmail work and preserves raw captures.
API requests use a 30-second socket timeout and bounded transient retries.

Mail listing scans matching subjects on every run with pagination and skips known
IDs before downloading; exact decoded subject-prefix checking happens locally.
This simple approach recovers after arbitrarily long downtime without a lossy date
watermark. Spam/trash are excluded by Gmail's default. At high mailbox volume,
consider an overlapping date window plus periodic reconciliation. Gmail API search
and pagination behavior are documented in [messages.list](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/list).

## Identity, selection and limitations

Critical Mention is passive Gmail ingestion. Parsing uses delivered MIME only;
it never renders email HTML, follows email links, loads images/styles/pixels,
generates remote previews, or requests vendor websites. `resolve_title_links` is
ignored even in older private configs. The compatibility resolver returns its input
without requests or cached alias lookup. Original hrefs and raw messages stay in
the private sidecar; SendGrid query strings are opaque and are never decoded to
discover destinations. Only a title href on a publisher host or an explicitly
labelled Publisher URL / Article URL field can provide a publisher link locally.
Explicit Media ID and Clip ID fields are retained without decoding tracking tokens.

Publisher URL equality removes only UTM/fbclid/gclid parameters. Local content
matching requires an identical normalized headline, outlet, publication day and
SHA-256 hash of a substantive excerpt (at least 100 characters and 16 words).
Headlines/outlets use Unicode NFKC, case folding, HTML text extraction and punctuation/
whitespace normalization. Excerpt hashes preserve punctuation and numeric signs.
Different outlets remain separate even for identical
syndicated text. Collection dates do not count as publication dates for cross-source
matching. Identical CM emails can match on collection day within CM only. Headlines
without sufficient excerpt/date evidence stay separate with `potential_duplicates`
in the private observations. Conflicting publisher destinations also stay separate.
No embedding/model service is used for duplicate identity; semantic similarity
alone would not meet this precision threshold.

A confident match to an existing Google Alerts record uses its publisher URL as
`preferred_editorial_url`. Critical Mention attribution, matching evidence, original
URL and extracted fields remain in private source observations, including when the
existing archive/queue record prevents a second exported row. The UI does not yet
display this sidecar provenance. Matching consults archive metadata, current queue
rows and durable observations, so evidence survives restarts.

Broadcast matching requires both records to be broadcast, matching station and
explicit clip ID, or matching station, program, day, start/end timestamps and
transcript hash. Conflicting clip IDs remain distinct. Local record fragments
preserve different clips behind the same landing URL. Program and clip ID also
participate in parser-derived clip keys. Missing metadata favors retention.

Every CM row carries a passive flag. Ready, preview, article-worker and recovered
queue paths preserve its delivered text and clear remote images without fetching
even an explicit publisher URL. Shared HTTP/feed/preview requests and browser
navigation also block Critical Mention, Onclusive and SendGrid hosts. HTTP and
browser redirect hops are checked before each request; browser assets, frames and
popups use the same guard, with service workers disabled. These safeguards apply
to non-CM article retrieval too, preventing an unrelated feed or publisher redirect
from reaching known vendor/tracking hosts. Custom email tracking domains remain
protected by the CM row's passive flag.

Different clips of one airing and related stories are retained separately. Automatic
airing clustering/editorial grouping beyond exact local evidence is deferred.
The existing report draft already suppresses identical
normalized headlines; editorial review remains necessary for related clips and
syndication. Do not treat that draft suppression as deletion from analytical data.
The UI is unchanged and does not yet display sidecar provenance. Gmail failures,
held parsing errors, extracted counts and existing classifier/export outcomes are
logged. Retained sidecar mentions are replayed idempotently into the queue, allowing
recovery when a crash happens between email processing, queue persistence and CSV export.

## Classification recommendations

TRICARE now includes purpose-based commercial screening before normal queueing and
inside the existing relevance call. See [implementation, captured-record results,
audit and rollback details](tricare-commercial-screening.md). Set
`commercial_screening: false` to restore the previous filtering path.

Keep `qwen3:8b` initially. It is already installed and avoids adding another runtime.
The machine has a Ryzen 9 7950X, approximately 95 GiB RAM and an RTX 4080 SUPER;
the Windows GPU memory inventory is truncated, so measure actual free VRAM before
choosing larger models. Ollama lists qwen3:8b at 5.2 GB and existing llama3.1:8b at
4.9 GB. Model-file size does not include inference context/KV-cache memory. See the
[Qwen3 model listing](https://ollama.com/library/qwen3:8b).

| Task | Immediate approach | Future candidate and tradeoff |
|---|---|---|
| Relevance, ads, incidental mentions | Existing Qwen plus optional analytical prompt; preserve rejects and raw evidence | TF-IDF + logistic regression: fast CPU inference, easy maintenance, needs labeled local examples; hybrid uncertain-case Qwen review |
| Topics | Keep report categories and manual selection | Supervised multilabel encoder, only after category definitions and labels stabilize |
| Entities | Preserve extracted outlet/station/vendor metadata | Rules for TRICARE/DHA/MHS plus contextual checks; pretrained NER for people/organizations, with military acronym evaluation |
| Target sentiment | Optional evidence-based prompt, -1/0/1 retained | Target-conditioned NLI or fine-tuned encoder; generic emotional-tone sentiment is not a substitute |
| Exact duplicates | Deterministic URL/vendor ID equality | Keep deterministic methods; models add error and latency without benefit |
| Related stories and syndication | Retain distinct publications/clips, editor selects | Embeddings + time/entity/outlet constraints for suggested clusters; never delete based on similarity alone |
| Long transcripts | Preserve full text locally; optional prompt uses up to 12,000 characters | Chunked target evidence extraction before sentiment; guard against missing context and duplicated airing segments |

[ModernBERT-base](https://huggingface.co/answerdotai/ModernBERT-base) is a potential
fine-tuning backbone with a documented 8,192-token context. It is not an out-of-the-box
TRICARE relevance or target-sentiment classifier. Training, tokenizer/runtime and
label maintenance add integration work. NLI offers a low-label baseline but needs
calibrated thresholds and checks for label wording sensitivity. Embeddings help
retrieve related coverage but similarity does not establish duplicate identity.
Any alternative must be measured for precision/recall, false exclusions, latency,
peak RAM/VRAM, failure rates and operational complexity before replacement.

Build a manually reviewed sample of 60–100 NEW feed/real-mail records covering DHA-
only/MHS-only relevance, acronym collisions, ads, fraud, proposed legislation,
access failures, improvements, mixed evidence and short/long broadcast excerpts.
Label analytical relevance separately from editorial selection, target entity,
target sentiment, uncertainty and overall tone. Review without showing prior model
decisions, adjudicate disagreements, then compare frozen prompts/model versions
against a held-out portion. Reuse neither previous classifications nor synthetic
fixture expectations as unquestionable ground truth. No replacement model is
recommended as superior: no representative human-labeled benchmark was available.

## Files and validation

New: `criticalmention.py` (read-only capture, durable private sidecar, gated parser),
`tricare_sources.py` (opt-in feeds/prompts/provenance), optional Gmail requirements,
example config, backup utility, synthetic regression tests and this guide.
Modified: `tricare.py`, narrow source hooks in `resumable_updates.py`, optional strict
sentiment path in `aiFunc.py`, private-path ignore rules, README guide link and
`gitPush.py` branch guard. Publication is skipped on non-main branches so the hourly
publisher cannot commit development work. Normal main-branch publication remains.

Run `pipenv run python -m unittest discover -s tests -v` for regression checks.
The passive-ingestion implementation passes 88 offline tests, including parser,
local identity/provenance, legacy-configuration and saved-queue behavior, and
blocked HTTP/browser redirects for documents and assets. No live vendor or tracker
requests are needed for validation. An earlier run during heavy
Git backup packing hit two pre-existing short process-start deadlines; after ending
that competing packer, the full suite passed without changing those tests.
The standalone Git bundle was cloned into a separate rehearsal directory and passed
`git fsck --full`; original collector content matched after Git line-ending normalization.
Live Google Alerts retrieval returned 20 entries each for TRICARE, MHS and DHA on
December 15. No production articles were processed during that connectivity check.
Transport/parser fixtures test mechanics, not the actual Critical Mention layout
or classifier accuracy. Outstanding acceptance checks: real OAuth/retrieval, real
sender/format validation, manually reviewed classification sample, real broadcast
and broadcast deduplication, copied-data UI/report review, then production approval.
Tracking-link resolution is outside the integration's permitted behavior and is
not an acceptance check.
