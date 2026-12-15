# TRICARE commercial-content screening

Implemented December 15, 2026 in the development workflow. This enhancement applies
to TRICARE/DHA/MHS only. The Flask application and other client classifiers retain
their existing behavior. Gmail enablement and live publication remain separate
deployment steps.

## Where filtering happens

TRICARE source definitions carry an optional screening marker. Collection records
source observations first, then runs inexpensive rules before adding candidates to
the normal processing queue. This preserves attribution and raw content for items
that are excluded. The TRICARE classifier also applies screening to saved review
backlogs before calling Ollama.

Rules use delivered text and explicit item metadata, never outlet blacklists or
tracking-link destinations. Combinations of a provider sales pitch and an insurance
acceptance list identify ads. Commercial launch text with a biography-only DHA
reference identifies incidental matches. Discount-program disclaimers and launch
language distinguish product promotion from changes in actual insurance benefits.
Retail controls and explicit paid-content labels cover other unmistakable cases.

Substantive benefit/cost/access changes, contractor/network/claims/pharmacy coverage,
and reporting cues protect potentially legitimate material from these rules. An
unclear or truncated excerpt proceeds to normal classification. Television/radio
format alone, a company name, a press-release publisher, or drug terminology never
establishes commercial exclusion.

The existing `qwen3:8b` relevance call includes the remaining commercial screening;
there is no second LLM call or new model dependency. It returns the existing
relevance decisions, an explicit commercial exclusion category, or `uncertain`.
Uncertain/malformed responses remain pending, are audited, and do not count as
relevant coverage. Existing editorial relevance criteria continue to apply.
Reddit discussions retain their existing source acceptance unless promotional or
false-keyword cues require purpose classification.

The shared AI engine has an optional response parser; callers that omit it retain
their previous behavior. Only the TRICARE wrapper supplies this parser.

## Audit and repeat processing

The private `masterdata/tricare-screening.sqlite` under the selected `work_root`
stores the original record payload, exclusion criterion, evidence, decision stage,
processing time, policy version and content fingerprint. `commercial_audit` can
override this path but must still satisfy private-path validation.

The policy is `commercial-v1`, scoped separately to analytical and editorial modes.
Fingerprints preserve the opaque original URL and content, exclude transient
collection timestamps, and allow changed content to be reconsidered. Excluded
fingerprints are checked before rules or Ollama on subsequent collections.
Accepted items use normal archive deduplication. Uncertain items stay in the
resumable queue for further classification.

Commercial exclusions use this durable audit rather than the legacy 30-day
relevance rejection CSV. Ordinary editorial rejections retain the existing cache.
Raw MIME and the Critical Mention mentions table remain intact.

## Results on locally captured content

The replay used all 98 Critical Mention records from the completed 2:08 PM trial:
93 web records and five radio records. These include many syndicated copies of two
business announcements, so the sample is not 98 independent story types.

| Primary exclusion criterion | Python rules | Existing relevance call | Total |
| --- | ---: | ---: | ---: |
| Broadcast advertisements | 5 | 0 | 5 |
| Provider marketing, outside broadcast ads | 0 | 0 | 0 |
| Commercial product/service releases | 9 | 1 | 10 |
| Sponsored content / advertorials | 0 | 0 | 0 |
| Product listings / commercial landing pages | 0 | 0 | 0 |
| Investor relations announcements | 0 | 0 | 0 |
| Incidental military-health references in commercial content | 71 | 0 | 71 |
| Clear false keyword / transcription matches | 0 | 0 | 0 |
| **Commercial exclusions** | **85** | **1** | **86** |
| Ordinary editorial irrelevance, separately counted | 0 | 6 | 6 |
| Retained as relevant | 0 | 6 | 6 |

Categories are mutually exclusive primary reasons. For example, the five provider
radio advertisements are counted under broadcast ads, not counted again as provider
marketing. Zero means no captured item received that primary classification; it
does not establish that future records cannot contain that type of content.

Representative exclusions:

- Little River Medical Center radio spots combine a clinic-services pitch with
  accepted Medicare/Medicaid/TRICARE insurance. Three spots were captured.
- Resilience Counseling's radio spot promotes remote services, lists accepted
  insurance and runs alongside other advertisements.
- Fairbanks Hearing's radio spot lists TRICARE insurance and asks listeners to
  make an appointment/call today. Its access-oriented title alone would have
  obscured the promotional purpose evident in the transcript.
- MilitaryRx/ScriptSave launch releases describe a prescription discount product
  that is explicitly not insurance, with no federal endorsement. Nine copies were
  caught by rules; a rewritten version was excluded by the existing model call.
- NAVA Edge/Zensights launch releases promote business services. The sole DHA
  connection in the captured excerpts is a founding executive's previous position.
  Seventy-one records matched this combination, without using brand/outlet rules.

Retained material included retirement coverage/enrollment guidance, military health
funding and survivor-benefits legislation, USNH Rota medical readiness coverage,
and both WellQor therapy-access announcements. The latter describe actual TRICARE
plan participation and concrete access information, so they were deliberately
passed through rather than rejected merely for being provider announcements.

## Potential false positives and review limits

The five broadcast spots have persuasive sales language, but the local-provider
access information still merits spot checking before production use. These rules
should not be generalized to every insurance-acceptance announcement.

The WellQor records are a useful boundary case: promotional language accompanies
new access information, and both were retained. Editors may ultimately decide
they are insufficiently newsworthy. Retention is preferable to a broad provider
marketing rule that would also discard meaningful network changes.

The hospital-finance/CEO article and Navy civilian profile reached the model and
were rejected for ordinary editorial relevance, not by commercial rules. Those
are sensible candidates for editorial review if a broader analytical collection
is desired. The other ordinary rejections were a Humana investment analysis, two
advisory-business spin-out summaries and a Medicare-focused cancer-test story.

Eighteen sanitized captured excerpts are regression fixtures. Controls also cover
independent contractor/claims reporting, pharmacy access, drug coverage, meaningful
contractor announcements, government information, television news and advertisements
quoted inside reporting. These checks establish the behavior on the reviewed
examples; they are not a measured population-level precision/recall benchmark.

## Processing measurements

- Python rules evaluated 98 records in approximately **0.017 seconds**.
- **13 model calls** remained; **85 of 98 calls (86.7%)** were avoided by rules.
- The classification/audit replay completed in **54.6 seconds**.
- Replaying all 92 excluded records produced **zero additional model calls**.
- At the observed approximately 4.2 seconds per remaining call, avoiding 85 calls
  corresponds to roughly six minutes of model processing. This is an estimate,
  not a measured full-ingestion comparison.

The earlier trial's 622-second classification phase included 131 candidates from
both Gmail and Google Alerts. It is not an equivalent benchmark. The new replay
did not collect mail, retrieve articles, or repeat sentiment analysis.

## Preview and evidence

The local preview now contains 54 recent records, including six Critical Mention
records. Seven previously accepted promotional entries were removed, and two
additional relevant records were retained. The original 59-record trial export,
archive and raw email store are preserved.

- Combined preview: <http://127.0.0.1:5051/live_view/tricare.csv>
- Critical Mention preview: <http://127.0.0.1:5051/live_view/criticalmention.csv>
- Private replay results: `criticalmention-local/commercial-evaluation/results.json`
- Full private decision list: `criticalmention-local/commercial-evaluation/decisions.csv`
- Private preview comparison: `criticalmention-local/commercial-evaluation/preview-comparison.json`
- Private versioned audit: `criticalmention-local/commercial-evaluation/work/masterdata/tricare-screening.sqlite`

All unresolved URLs remain opaque manual-review identifiers. Evaluation made no
requests to Critical Mention, Onclusive, SendGrid, publishers or email assets.
Only the local Ollama endpoint was used. Existing passive-ingestion regressions
continue to verify HTTP/browser redirect blocking and asset handling.

## Rollback and validation

Set `commercial_screening` to `false` in the config used by the TRICARE runner and
start a new process. This disables source screening, including screening markers
in previously saved source queues, the prompt extension and the commercial audit
cache. Commercial decisions do not contaminate the legacy relevance cache.
Raw captures and the audit remain available. When no config is normally supplied,
a private config containing only `{"commercial_screening": false}` preserves the
other default workflow settings.

The pre-enhancement source and trial-output snapshot is under
`.local-backups/commercial-filter-before-20261215T1510`. Review files there before
restoring anything; the snapshot is independent of ongoing hourly data updates.
The preview can return to the original export under
`criticalmention-local/scheduled-trial/work/uploads`.

Run `pipenv run python -m unittest discover -s tests -v`. The checks include private
audit persistence, cached exclusions, changed content, disabled-feature rollback,
saved source markers, uncertain queue retention/counting, other-client isolation,
and the existing passive-ingestion regressions.
The final full suite passed **103 tests**.
