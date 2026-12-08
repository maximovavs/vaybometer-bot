# Cyprus P1-C — isolated Provider Capability Probe R1

**Status:** offline candidate; no provider results are claimed. This is diagnostic code, not a publisher, a provider migration, or a new generation backend. No existing source, workflow, provider defaults, secrets, or production configuration changes. Do not execute live mode without separate, explicit bounded authorization.

## Provenance

Repository: `maximovavs/vaybometer-bot`. Reviewed main `184f28a89af48d914d60ab6581576ae517b56ea8`, tree `f81ddd389ef349de0e1bc88b8f4d8fe26db2417a`. Production source references: `world_en/imagegen.py` blob `5c39dbed88689da97130d51aa98b5524f1b68a71`; `cyprus_provider_image_qa.py` blob `5a1a20389ebca75ee7777dcc7ce9233fafe75b5c`. The separate Horde opt-out patch (SHA-256 `48eae731bb1f307a70685e6f27aca780293c61b20e2f9d33d66faa7f3eae46ee`) is NOT incorporated.

Reviewed official contracts (8 December 2026; documentation and public source only, not service calls):

- Pollinations [authentication](https://github.com/pollinations/pollinations/blob/37c6706ee38ac29a1cfe040ae66abaf9a3a0dba7/gen.pollinations.ai/src/docs/authentication.md), [account](https://github.com/pollinations/pollinations/blob/37c6706ee38ac29a1cfe040ae66abaf9a3a0dba7/gen.pollinations.ai/src/docs/account.md), [models](https://github.com/pollinations/pollinations/blob/37c6706ee38ac29a1cfe040ae66abaf9a3a0dba7/gen.pollinations.ai/src/docs/models.md), [image generation](https://github.com/pollinations/pollinations/blob/37c6706ee38ac29a1cfe040ae66abaf9a3a0dba7/gen.pollinations.ai/src/docs/image-generation.md), [account implementation](https://github.com/pollinations/pollinations/blob/37c6706ee38ac29a1cfe040ae66abaf9a3a0dba7/enter.pollinations.ai/src/routes/account.ts#L2538-L2709), [key tests](https://github.com/pollinations/pollinations/blob/37c6706ee38ac29a1cfe040ae66abaf9a3a0dba7/enter.pollinations.ai/test/account-key.test.ts).
- AI Horde [API reference](https://aihorde.net/api/), [FindUser implementation](https://github.com/Haidra-Org/AI-Horde/blob/469a9b65d3f3e46009fffa6536dc92ce244aea4c/horde/apis/v2/base.py#L3478-L3537), [UserDetails model](https://github.com/Haidra-Org/AI-Horde/blob/469a9b65d3f3e46009fffa6536dc92ce244aea4c/horde/apis/models/v2.py#L1700), [project README](https://github.com/Haidra-Org/AI-Horde/blob/469a9b65d3f3e46009fffa6536dc92ce244aea4c/README.md).
- Google [OpenAI compatibility](https://ai.google.dev/gemini-api/docs/openai), [models](https://ai.google.dev/gemini-api/docs/models), [models API](https://ai.google.dev/api/models). Listing a model does not demonstrate actual multimodal structured inference, quota, price or semantic accuracy. A legacy model may be aliased to a replacement. No new model has been selected for production.

## Offline use (no credentials or network)

From repository root, Python 3.11+ standard library only:

```sh
python tools/provider_capability_probe/probe.py
python tools/provider_capability_probe/run_offline_tests.py
```

The first command prints a plan with zero calls. The second runs mock-only tests under an in-process network audit guard. The parity test reads the production QA module as AST, never imports it or invokes an SDK. If that file is missing, parity is skipped and must not be reported as a full-checkout test pass. All fixture credentials are fabricated. No dependency installation is needed for this isolated suite. Do not run live mode as part of CI. No workflow is supplied by R1.

## Metadata-only live contract — NOT authorized by this patch

A subsequent explicit owner authorization must identify exact accepted commit/tree or file hashes, current main and scope, execution surface, one execution, and the providers allowed. Use trusted Linux main-thread execution, system TLS trust and owner-controlled secure environment injection of existing credentials; no shell tracing, HTTP debugging, proxy overrides, credential exports to reports, or artifact containing environment. Never paste credentials into chat or put them in command arguments. No access to repository secrets is assumed. The CLI switch is a technical gate, **not** owner authorization. An outer process supervisor is required (Linux `timeout`); the in-process alarm may not promptly interrupt a native blocking resolver.

If all three providers are authorized, the future command is:

```sh
timeout --signal=TERM --kill-after=5s 60s python tools/provider_capability_probe/probe.py --live-metadata --acknowledge-read-only
```

Use repeated `--provider pollinations`, `--provider horde`, `--provider gemini` to restrict the run. Both live flags are required. No retry on ambiguous results; no repeated run or alternate host. Allow a maximum of five attempted requests, each route at most once. Socket timeout 8 seconds; per-route Linux alarm 10 seconds; summed alarms 50 seconds; outer supervisor terminates at 60 seconds and force-kills after a further 5 seconds if needed. No pagination. Maximum body 2 MiB; non-200 bodies are discarded unread. No redirects, no query-string credentials, no proxy discovery, no raw responses or exception strings in the report. JSON only, reject duplicate keys; TLS verifies host/certificate; no automatic TLS key logging. All route host/path/method combinations are fixed. Every request reserves budget before transport; `request_attempts` is an upper bound on attempts, not proof packets were sent. Process exit 0 means the diagnostic ran, not that any provider is usable. Timeout/termination/unknown response is not a successful check.

| Provider | Fixed GET URL | Auth | Max | Meaning |
|---|---|---|---:|---|
| Pollinations | `https://gen.pollinations.ai/account/key` | Bearer | 1 | Check explicit valid boolean and key type; account/model scopes and budget states. Missing credentials or app key: skip. |
| Pollinations | `https://gen.pollinations.ai/account/balance` | Bearer | 1 | Only after a reported valid secret key; visible balance state. 403 may be scope restriction, not key revocation. |
| Pollinations | `https://gen.pollinations.ai/v1/models?source=official&category=image&limit=100` | Bearer | 1 | After reported valid secret key; inspect reviewed candidate model and advertised image routes. This is discovery, not generation. |
| AI Horde | `https://aihorde.net/api/v2/find_user` | `apikey`, `Client-Agent` | 1 | Account lookup for configured non-anonymous credential. Never switch to anonymous or submit a job. |
| Gemini | `https://generativelanguage.googleapis.com/v1beta/openai/models` | Bearer | 1 | Check listed IDs on returned page; compare effective primary and availability fallback. No completion. |

Credential aliases follow production precedence exactly: Pollinations first truthy raw `POLLINATIONS_TOKEN`, `POLLINATIONS_API_KEY`, `POLLINATIONS_KEY`, then strip; Horde first nonblank stripped `STABLE_HORDE_API_KEY`, `HORDE_API_KEY`; Gemini `GEMINI_API_KEY`. Empty and explicit Horde anonymous `0000000000` do not cause any request. Report contains no key, header value, arbitrary environment value, account ID, username, email, balance amount, unknown provider model string, raw response, traceback, or generated image. Key types, scope/budget states, known public model IDs, counts, HTTP statuses and fixed classifications only. Pollinations `pollenBudget:null` means unbudgeted key using account balance, not unlimited funds; `questPollenOnly` is reported if known. Positive balance is not a sufficient-price check. The candidate `black-forest-labs/flux.1-schnell` is a documented example for comparison, not a production choice. `NOT_IN_RETURNED_PAGE` cannot prove absence from the complete catalog. Horde `find_user` may accept a shared key, so lookup success does not prove generation authorization; 404 is reported as lookup not found, 401 authentication rejected, 403 access denied. Metadata uses the canonical Horde host, not the existing legacy host. Gemini reports reviewed QA-relevant public IDs from the catalog and count of other IDs, never unreviewed raw IDs. Primary/fallback presence is scoped to the returned page; explicit production override is checked without echoing it. Metadata success cannot prove availability of any billable action, model quality, lack of watermark, or real production delivery.

## Later paid/active checks — separately authorized and not implemented in R1

The transport contains no generation endpoint or POST path and no generation/QA CLI option. The `qa_contract_shape` helper is an offline wire-format check only; it cannot judge pixels, mark an image acceptable, or authorize publication. A successful metadata report only informs a later reviewed diagnostic. Separate code and explicit authorization are needed for every active stage. The following limits are proposed ceilings, not currently authorized actions. Exact model, fixture bytes/hash, price estimate and maximum approved monetary exposure must be agreed before any active request. If the provider cannot enforce a safe budget, STOP; Pollinations estimates are not absolute final charges.

| Active check | Proposed ceiling and conditions |
|---|---|
| Pollinations image capability | One authenticated generation request on reviewed official image model via `GET https://gen.pollinations.ai/image/{prompt}` with fixed harmless synthetic prompt, approved dimensions and exact model. No query credential or retry, no automatic model switch, no logo-removal workaround. Only after explicit permission and budget review; use bounded timeout and bytes. Inspect returned bytes with existing technical/content guard, no delivery. |
| Horde configured-key generation | At most one authenticated `POST https://aihorde.net/api/v2/generate/async` after successful lookup and separately approved request. Fixed non-personal prompt, `nsfw=false`, `censor_nsfw=true`, `n=1`, no anonymous retry or resubmission. At most 12 check GETs over a 60-second polling window; one result GET only if complete; no follow-up upload, no unreviewed download/redirect. Separate review of bounded result retrieval and queue cancellation semantics before implementation. Stop on timeout; do not assume remote job cancellation. |
| Gemini structured QA | One exact model that was listed or otherwise verified, two separately reviewed local image fixtures (positive, negative), at most two completion requests total, one per fixture. Use existing `_gemini_structured_evaluator` contract at `https://generativelanguage.googleapis.com/v1beta/openai/chat/completions`, Bearer, inline image data URL, strict nested `json_schema`, exactly nine required booleans, `additionalProperties:false`, `max_tokens=4096`, production temperature policy, 25s SDK timeout plus outer supervisor, zero SDK retries, no model fallback. Review exact non-personal fixture hashes, size cap and costs first. Confirm single choice, `finish_reason=stop`, no refusal, strict JSON and exact key set, then compare actual checks to independently labeled fixture truth and existing `_structured_verdict`. A schema-valid response is not a semantic acceptance; a positive/negative smoke test is not a full Golden Set. |

No paid checks until their own exact bounded authorization, no production default/model changes, no QA bypass, no weakened watermark/weather/geography/perceptual checks, no Telegram, no publisher or history/receipt changes. Do not use any of these checks to trigger a real publication. Production acceptance is separate, via natural scheduled runs.
