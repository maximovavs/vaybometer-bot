# Cyprus Night Minimum R8.5 — one autonomous diagnostic pilot

**OFF by default.** This is a shadow capture adapter, not a production source,
forecast, scheduler for daily publications or permission to run a pilot. The
previous R8.4 authorization dated 2026-12-11 expired before any provider request.
No missed request is caught up. No WSL, home computer or user action at capture
time is required.

## Design and invariants

* Existing R8.3 capture modules and five imported Git blobs are unchanged. The
  R8.4 pilot from the accepted package `da70d6beb16724515ab58f6d37f9d15dc990cd30d0a42ed25401b009f486a383`
  is adapted as a library: configure the exact date, checkout and independently
  verified guard report once; remove the standalone live CLI. Its capture worker,
  watchdog, transport, targets, evidence archive and `run_live` body are unchanged.
* `schedule: 17 12 * * *` UTC starts a standard public-repository Ubuntu runner
  early (14:17 Cyprus in winter, 15:17 in summer). There is no `push`, `pull_request`,
  manual dispatch or rerun capture path. The current date must equal the one
  authorized date; unset authorization means no runner job. Dates after the
  authorized date skip without claiming or calling a weather provider.
* Wait until 16:50 Cyprus, then perform live guards. Claim and post-claim recheck
  must finish before 16:54; foreground driver must start before 16:55. A late,
  dropped or queued run fails closed; do not extend the weather windows.
* Fixed original local targets: 16:55 forecast (ECMWF IFS 06 UTC run for the
  authorized day, exact TROODOS point/request), 18:03 DoM slot 18:00 and 18:13
  DoM slot 18:10. Both DoM requests include TROODOS and PRODROMOS. Night is
  18:00–09:00 Asia/Nicosia, forecast requested before the night. Parent and worker
  use the same immutable date. Dispatch grace <5 s, per-operation 30 s,
  capture process GNU timeout 5400 s, entire Actions job 270 min (below 6 h).
* Three provider GET maximum (one forecast, two DoM), no retry, fallback,
  catch-up, repeated session, payment, API credentials or publication. The 40 MiB
  original capture storage limit remains. GitHub guard reads, claim and artifact
  upload are distinct from weather-provider GETs.
* Source approval `MISSING`, `publication_eligible=false`, night minimum null,
  frost and road ice `UNKNOWN`, even after three successful records. A short
  smoke pilot is not overnight accuracy, verified station-time or source approval.

## Offline review of an adapter refresh

The v1 authorization already accepts a newly reviewed adapter PR and its **own**
signed squash; no runtime allowlist or alternative anchor is required. After
independent code merges, review a real adapter refresh and let its squash become
the exact anchor. A later unrelated code or workflow merge blocks activation
again. Do not repoint an older PR at a newer SHA or expand collector scope.

The offline review helper checks that a successful canonical PR job actually
tested the same tree as the signed adapter squash. Use a reviewer-controlled
JSON snapshot with five keys: `pr` (merged PR metadata), `main` (exact current
main commit REST metadata including verification), `ci` (run metadata),
`job` (the successful Offline regressions job with steps), and `checkout`
(the Git commit object for the actual synthetic merge). Save the complete
canonical job log separately. Evidence must come from the trusted repository,
not from candidate-controlled text; the helper does not fetch or authenticate
saved files and must not be used to approve old main as current. CI head and a
green badge alone do not prove tree parity.

```sh
python -I -B tools/night_minimum_probe/r85_anchor_review.py \
  snapshot.json canonical-job.log --pr PR --head FULL_HEAD \
  --ci RUN_ID --main FULL_SIGNED_SQUASH
```

A PASS is an **offline evidence result only**. It does not activate the pilot,
create a claim or permit provider calls; exact date, approvals, licensing,
repository and live collector guards below remain unchanged.

## Future activation — deliberately not part of offline PR/merge

Set only `CY_NIGHT_R85_AUTHORIZATION` in a separately authorized activation,
**after** accepted native offline CI, reviewed squash merge and a fresh
verification of public repository, standard runner, Actions permissions, artifact
retention, absence of the claim tag, exact new merge/tree, CI and open PRs.
Confirm no paid GitHub runner/storage obligation and actual noncommercial research
purpose. Raw weather evidence and guard metadata are accessible to GitHub readers
of this public repo; explicitly authorize that disclosure for this diagnostic only.
Check the license documents again at activation. The code accepts an attestation
reviewed at most 48 h before the fixed forecast time; it does not fetch license
pages in the live job or assert that terms cannot change. Do not activate if
terms/purpose or public evidence permission are ambiguous.

Example **schema only** (invalid placeholders are intentional, not authorization):

```json
{
  "schema": "cy-night-r85-one-pilot-v1",
  "date": "YYYY-MM-DD",
  "anchor": "EXACT_VERIFIED_R85_MERGE_SHA",
  "anchor_tree": "EXACT_R85_MERGE_TREE",
  "adapter_pr": 0,
  "adapter_head": "EXACT_ACCEPTED_PR_HEAD",
  "adapter_ci": 0,
  "open_prs": [],
  "authorized_at_utc": "YYYY-MM-DDTHH:MM:SS+00:00",
  "license_reviewed_at_utc": "YYYY-MM-DDTHH:MM:SS+00:00",
  "noncommercial_research": true,
  "public_evidence_ok": true,
  "allow_signed_collectors": true,
  "budget_eur": 0
}
```

The `anchor` is the accepted R8.5 squash merge, not an arbitrary later main.
`open_prs` is an exact list of `{number, head, draft}`; any unapproved status,
head or list change stops the job. Historical PR #145/#147 merge identities and
canonical CI remain pinned; R8.5 PR and its canonical CI must also match.
Reconcile only a linear chain of at most eight signed, valid, bot-authored,
modified-only SafeCast/Schumann data commits between the anchor and live main.
Check successful scheduled collector run on exact parent, job, time containment
and exact signed-commit marker in its log. Allowlist is `data/safecast_cy.json`
OR the Schumann trio `schumann_hourly.json`, `schumann_amp_48h.png`,
`schumann_amp_7d.png`. No mixed/renamed/other paths, unsigned commits, code or
workflow drift. Unavailable or ambiguous logs stop. The immutable scheduled
checkout may be an earlier member of this verified data-only chain; the report
separately records its SHA/tree and fresh live main/tree. All five module bytes,
R8.3 fake-transport fixture, clean checkout and adapter/workflow blobs are checked.
Freshness is measured from the beginning of the live check, not its completion.

## One-shot budget: future, separate authorization of ONE create-only ref

The scheduled prepare step may make exactly one `POST /git/refs`, creating
`refs/tags/cy-night-r85-one-pilot` at verified main, only after all guards.
`201` with exact ref and commit is mandatory. Any other response, conflict,
network ambiguity, or post-claim drift stops without starting capture. No
existing-ref reuse, deletion, update, rearming, retry or alternative tag. The tag
is global to R8.5, not a date or run-specific tag, so changing a date cannot reset
this budget. A claim consumed without a weather request is still consumed.
**Do not delete or move this tag.** The one-shot guarantee assumes the repository
administrator and other tools do not remove/modify it. An explicit future
replacement pilot requires a different reviewed authorization/design. A tag
ruleset protecting update/deletion is optional only if separately authorized;
this candidate does not change repository permissions/rulesets or create a tag.

`concurrency` and first-attempt checks add defense in depth; they are not the
persistent claim. The claim step alone receives `GH_TOKEN`; `checkout` does not
persist credentials. Capture uses a separate `env -i` process with only the
explicit nonsecret context. Job `contents: write` is required for the single
future claim; verify policy permits the exact ref creation before activation.
GitHub's GITHUB_TOKEN-generated create event does not ordinarily trigger another
workflow. No production tokens, Telegram, schedulers, external servers or paid
services are used. No permission test by mutation is authorized during offline
acceptance.

## Evidence and known limits

Every completed/STOP execution on the authorized date attempts to create
`R85_Evidence.zip` and its SHA-256, with file-size/hash manifest. It includes the
original R8.4 archive and raw envelopes/bytes when complete; otherwise preserve
unmodified partial files, guard, claim intent/receipt, and terminal/STOP metadata.
No `SHADOW_PILOT_COMPLETE` promotion from synthetic records or invalid nested
hashes. If a capture-start marker exists without verified terminal evidence, use
conservative bounds (confirmed lower bound 0, upper bound 3), not a fabricated
zero. If the wrapper cannot package evidence, attempt raw artifact upload. A
runner crash, hard job cancellation, dropped schedule or artifact service failure
can prevent final upload; the permanent claim remains consumed if created. No
restart after such ambiguity. The artifact has 30-day requested retention and
`overwrite: false`; download the result from Actions whenever convenient within
retention. A workflow conclusion is not sufficient proof of capture; review the
artifact/manifest. No actual hosted live execution, permissions proof or paid
service usage has been performed by this offline change.

## Reference documentation (reviewed 2026-12-11, not live data requests)

- GitHub Actions public standard runners: https://docs.github.com/en/actions/concepts/billing-and-usage
- 6-hour hosted job limit: https://docs.github.com/en/actions/reference/limits
- Schedule delay/drop/default branch: https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows
- Create-only ref API: https://docs.github.com/en/rest/git/refs#create-a-reference
- GITHUB_TOKEN events: https://docs.github.com/en/actions/concepts/security/github_token
- Artifacts/access: https://docs.github.com/en/actions/how-tos/manage-workflow-runs/download-workflow-artifacts
- Open-Meteo terms and free Single Runs eligibility: https://open-meteo.com/en/terms and https://open-meteo.com/en/pricing
- Cyprus DoM dataset 405, CC BY 4.0, preliminary values: https://www.data.gov.cy/en/dataset/405

Offline canonical CI command: `python -I -B tests/test_cyprus_night_r85.py`.
Mock API/claim, real local fork with original R8.3 fake transport, audited zero
network/subprocess attempts. The source schema/operational qualification is not
reopened by this adapter. Full native GitHub-hosted CI is a separate guarded
Draft PR stage; merge and activation remain separate permissions.
