# Helix and Hawk contract

For Helix developers implementing E03 (A3.1.1, A3.2.3, A3.2.5, A3.2.7) against Hawk.

## 1. Overview

Helix pushes entities that need processing to Hawk. Hawk runs the job and writes the result back to Helix through the HULK bulk edit (A3.1.1). Nothing comes back inline in the push response.

1. The Helix sweep (or an explicit action) pushes entities to `POST /api/v1/push/<job>/`.
2. Hawk stores them durably, then answers 202 with a run URL.
3. Hawk computes results and caches them.
4. Hawk calls `triggerHulkBulkEdit` with the results, the job's trigger action and the preconditions Helix sent.
5. Helix checks the preconditions per entity, writes or rejects, and records the outcome.

| Part | Owner |
| --- | --- |
| `hawk_processing_needed`, `hawk_hash`, sweep, resend threshold, `hawk_last_sent`, `hawk_request_count`, request-count alert | Helix (A3.2.3, A3.2.4, A3.2.5) |
| Push API, queues, dedupe, result cache, job compute, run pages | Hawk (E04) |
| Bulk-edit mutation, trigger actions, field allowlists, stale check, per-entity outcome | Helix (A3.1.1, A3.2.5, A3.2.7) |
| Calling the bulk edit with results, storing the returned `HulkBulkImport` id | Hawk |
| Hawk's Helix account | Helix (A4.1.4 asks for it) |

### Contract versioning

All routes are under `/api/v1/`. `openapi.json` at the root of this repo is the machine-readable contract for the push and jobs routes. This document covers what the schema cannot express: status code meaning, dedupe, write-back and Helix requirements.

Helix pins `openapi.json` from the Hawk commit it targets at `apps/hawk/client/openapi.json`. `apps/hawk/client/regen.sh` generates pydantic v2 models from it (datamodel-codegen, Python 3.8 target), and Helix commits both. Regenerate when `openapi.json` changes. The narrative and PFA inputs are provisional (section 10) and will change within `/api/v1/`.

## 2. Authentication (Helix to Hawk)

Every route needs `Authorization: Bearer <token>`. The token belongs to a Hawk `ApiClient`. Use one ApiClient per Helix environment (for example `helix-alpha`, `helix-prod`). Hawk stores only the sha256 of the token and records `last_used_at`.

Create the client on the Hawk side:

```sh
./manage.py create_api_client --name helix-alpha --token-env HAWK_HELIX_PUSH_TOKEN
```

| Case | Result |
| --- | --- |
| `--token-env VAR` set, no client with that name | Creates the client with that token. |
| `--token-env VAR` set, client exists with the same token | No change, exit 0. Safe to run as an ArgoCD hook on every sync. |
| Client exists with a different token | Error, exit 1. |
| `VAR` empty or unset | Error, exit 1. |
| No `--token-env` | Generates a token and prints it once. |

The token is read from the environment, not argv, so it does not appear in process listings or hook logs. Helix keeps the same value as a secret.

To rotate: create a client under a new name, switch Helix to the new token, then deactivate the old client in Django admin. A deactivated client gets 401.

## 3. Push

One route per job. The path is the job name with hyphens:

| Job (= trigger action) | Route | Entity | Queues (default first) | Max entities per push |
| --- | --- | --- | --- | --- |
| `fill_pcode` | `POST /api/v1/push/fill-pcode/` | FigureLocation | `background` | 1000 |
| `fill_event_narrative` | `POST /api/v1/push/fill-event-narrative/` | Event | `background` | 100 |
| `fill_public_figure_analysis` | `POST /api/v1/push/fill-public-figure-analysis/` | Report | `priority` | 100 |

Helix ships `fill_pcode` and `fill_event_narrative`. `fill_public_figure_analysis`, the Report hawk fields and priority pushes arrive with E12. Helix's `push_entities(job, ids, queue)` is the entry point E12 uses. Hawk keeps the PFA job.

Body:

```json
{
  "queue": "background",
  "entities": [
    {
      "id": 123,
      "preconditions": {"hawk_hash": "9f2c..."},
      "input": {"lat": 27.7, "lon": 85.3, "country_code": "NPL"}
    }
  ]
}
```

- `queue` is optional and defaults to the job's default queue. Each job allows only the queues listed above.
- `entities` has 1 to the job's maximum entries. Ids are Helix ids, 1 to 2147483647, unique within one push.
- Unknown fields are rejected at every level: body, entity, `preconditions`, `input`.
- One push is one Hawk run for one job.

Per-job fields (exact types and constraints in `openapi.json`, schemas `<Job>Input`, `<Job>Preconditions`):

| Job | Input | Preconditions | Output Hawk writes |
| --- | --- | --- | --- |
| `fill_pcode` | `lat` (-90 to 90), `lon` (-180 to 180), `country_code` (ISO3) | `hawk_hash` | `pcode`, `pcode_source`, `pcode_accuracy` (`ADM0` to `ADM5`) |
| `fill_event_narrative` (provisional, OD-34) | `name`, `start_date`, `end_date`, `countries` (ISO3 list), `cause`, `event_narrative` (optional) | `hawk_hash` | `event_narrative_hawk` |
| `fill_public_figure_analysis` (provisional, OD-35) | `iso3`, `year`, `cause`, `category`, `sources`, `source_types`, `hazard_types`, `units`, `household_size_used`, `previous_aggregate` (optional), `current_aggregate` (optional), `expert_analysis` (optional) | `modified_at`, `unrounded_aggregate` | `public_figure_analysis_hawk` |

### Responses

| Status | Schema in `openapi.json` | Body | Meaning |
| --- | --- | --- | --- |
| 202 | `PushAccepted` | `{"run_id": "<uuid>", "run_url": "<absolute url>", "accepted": <int>}` | Every entity is stored and queued. |
| 400 | `ErrorDetail` | `{"detail": "Cannot parse request body"}` | Body is not JSON. Nothing was stored. |
| 401 | `ErrorDetail` | `{"detail": "Unauthorized"}` | Missing, unknown or deactivated token. |
| 422 | `ValidationErrors` | `{"detail": [{"type", "loc", "msg", "ctx"?}]}` | Invalid body. Nothing was stored. |
| 429 | `ErrorDetail` | `{"detail": "Background queue is full: <queued> queued, <pushed> pushed, limit <limit>."}` | Background queue full. Nothing was stored. |

Every push route declares these five. `GET /api/v1/jobs/` declares 200 and 401. A path with no job (for example `/api/v1/push/fill-nothing/`) gets Django's HTML 404 page; it is not in `openapi.json`.

422 covers: more entities than the job's maximum, an empty list, duplicate ids, an id out of range, unknown fields, missing fields, a queue the job does not allow, values out of range (for example `lat` above 90), infinite or NaN numbers (for example `1e400`), and strings containing NUL (`\u0000`).

Helix's sweep reads `loc` = `["body", "entities", <index>, ...]` from a 422 to find the refused entities, and pushes the rest of the batch again. Hawk keeps this `loc` shape stable within `/api/v1/`.

429 applies to the background queue only. A push is refused whole when the queued background entities plus the pushed ones would pass Hawk's limit (`HAWK_BACKGROUND_QUEUE_LIMIT`, 5000 by default). Entities in the push that replace already queued entities do not count twice. Priority pushes are never refused for capacity. The limit is a soft cap: entities Hawk puts back in the queue after a worker stops or dies are not checked against it, so the queue can briefly hold a few more.

### What Helix records

On 202, for every entity in the push:

- set `hawk_last_sent` to now
- increment `hawk_request_count`

Helix does not store `run_url`. Hawk's run pages find runs by Helix id (section 6): `/runs/?helix_id=<id>[&job=<name>]` lists the runs containing that id, of any entity type unless a job is given, and `/runs/<run uuid>/?helix_id=<id>` filters a run's entities. Both are staff only.

On a 422 that names entities by index, Helix's sweep sets `hawk_last_sent` to now and increments `hawk_request_count` on each named entity, then pushes the rest of the batch again. An entity Hawk keeps refusing therefore reaches the request-count alert without an accepted push.

On any other status, or a timeout, Helix changes nothing. The entities stay flagged and the sweep resends them after the resend threshold. A timed-out push may have been stored by Hawk; resending it is safe.

### Dedupe

Hawk dedupes by job, entity type and id, across pushes. The latest push wins:

- Re-pushing an entity that is still queued replaces it. Hawk uses the latest input and preconditions.
- Re-pushing an entity that Hawk is already processing queues it again. The earlier result is written, with the earlier preconditions, only if it goes out before the new push has a result; Helix's stale check rejects it if the entity changed. The new push is then processed and written. An earlier result is never written after a later one.
- Results are cached per job by input fields and job version (30 days by default). A repeat with unchanged input reuses the cached result and writes it with the current push's preconditions.

Resending the same entities is safe.

## 4. `GET /api/v1/jobs/`

Returns the current output version of each job, keyed by trigger action:

```json
{
  "fill_pcode": {"version": 1},
  "fill_event_narrative": {"version": 1},
  "fill_public_figure_analysis": {"version": 1}
}
```

A job's version is an integer. It goes up only when the job's output changes (logic, prompt, model, dataset) and never goes down. Hawk writes the same value to `hawk_version` with every result. Operators compare the two to find entities written by an older version (section 8).

## 5. Write-back (Helix implements, A3.1.1)

Hawk's side is in `apps/helix/pyhelix_writer.py` (`HAWK_HELIX_WRITER=pyhelix`). It sends its requests with httpx in pyhelix's request format. pyhelix has `trigger_hulk_bulk_edit()` and `HulkBulkImportBusyError` and installs with pip, so Hawk can switch to pyhelix from a Helix release tag (`subdirectory = "libs/pyhelix"`) later. The writer logs in with Helix's `login` mutation (email and password, cookie session) and logs in again once when Helix answers with a permission error. It then sends this mutation as a GraphQL multipart upload, like the existing HULK import:

```graphql
mutation hawkTriggerHulkBulkEdit($data: HulkBulkEditInputType!) {
  triggerHulkBulkEdit(data: $data) { ok errors result { id status } }
}
```

- `data` is `{"name": <name>, "triggerAction": <enum>, "editFile": <upload>}`. The multipart `map` is `{"0": ["variables.data.editFile"]}`; the file is `<name>.jsonl`, `application/x-jsonlines`.
- `triggerAction` is one of `FILL_PCODE`, `FILL_EVENT_NARRATIVE`, `FILL_PUBLIC_FIGURE_ANALYSIS`: the Hawk job name upper-cased.
- `name` is `hawk:<job>:<label>:<UTC time as YYYY-MM-DDTHH:MM:SSZ>`, for example `hawk:fill_pcode:flush:2026-12-04T10:00:00Z`. `<label>` is `flush` for background writes, and for priority writes the Hawk run uuid, or `priority` when one write covers entities of several runs. When one flush or priority write sends a job's entities in more than one bulk edit, each name ends in `:<n>`, numbered from 1: `hawk:fill_pcode:flush:2026-12-04T10:00:00Z:1`, then `:2`.
- `result.id` is the `HulkBulkImport` id. Hawk stores it on each entity it covers and shows it on the run page. Hawk does not poll the run; the outcome is recorded in Helix (A3.2.7).

Helix checks permissions, file size and the HULK lock in the request, without reading the file. Answers for the whole request:

| Helix answer | Cause | Hawk |
| --- | --- | --- |
| `ok: true`, `result.id` | Run created. | Stores the id. |
| `ok: false`, error contains "already pending or in progress" | Another HULK import is PENDING or IN_PROGRESS, or the lock recheck lost a race. | Busy: the entities wait (see Batching and timing). |
| `ok: false`, error names `HULK_BULK_EDIT_MAX_BYTES` | File over Helix's size limit (`HULK_BULK_EDIT_MAX_BYTES`, 10485760 bytes by default). | Too large (see Batching and timing). Not busy. |
| HTTP 413 | A proxy in front of Helix refused the request body, for example Traefik's 50 MiB limit. | Too large, as above. |
| Top-level GraphQL error "You do not have permission to perform this action." | Missing permission. A missing action permission adds "Missing permission: hulk.bulk_edit_<action>". | Logs in again once, then records a failed write. |
| Any other `ok: false`, GraphQL error, HTTP error or timeout | | Failed write. |

A file with more than `HULK_BULK_EDIT_MAX_LINES` (5000 by default) lines is accepted, but the run ends FAILED and nothing is applied. Hawk does not poll the run, so it marks those entities sent. `HAWK_WRITEBACK_MAX_ENTITIES` must not exceed Helix's configured line limit (section 9).

`editFile` is JSONL, one compact JSON object per line:

```json
{"id":123,"fields":{"pcode":"<pcode>","pcode_source":"<source>","pcode_accuracy":"ADM2","hawk_processing_needed":false,"hawk_version":1},"preconditions":{"hawk_hash":"9f2c..."}}
```

- `fields` is the job's output (section 3 table) plus `hawk_processing_needed: false` and `hawk_version`, for all three jobs. For `fill_public_figure_analysis` this needs `hawk_processing_needed` on Report, which E12 adds.
- `preconditions` is what Helix sent in the push for that entity, passed back unchanged: `hawk_hash` for `fill_pcode` and `fill_event_narrative`; `modified_at` and `unrounded_aggregate` for `fill_public_figure_analysis`.
- Hawk serializes preconditions as JSON, so `modified_at` comes back as an ISO 8601 string and may differ in format from what Helix sent. Compare parsed values, not strings.
- An entity whose job failed in Hawk is not in the file.
- Ids are unique within one file: one line per entity, from its latest push.

### Per-line outcomes

The Helix worker checks and applies each line on its own, and records the outcome in the run's files. A problem with one line never refuses the request:

- `rejected`: bad JSON, missing or extra keys, a field off the allowlist, wrong precondition keys, or a duplicate id (every line with that id).
- `not_found`: no entity with that id.
- `invalid`: a field value fails validation.
- `stale`: the stale check below fails.

The rest of the run goes on. Hawk does not read these outcomes. The entity stays flagged and Helix resends it after its resend threshold, except in the stale case below where its input can no longer be built.

Stale check: Helix locks the entity row, rebuilds the entity's current input and hashes it. It compares `preconditions.hawk_hash` with that hash, not with the stored `hawk_hash`. A mismatch is `stale`, and the entity stays flagged. If the stored `hawk_hash` differs from the rebuilt one, Helix stores the new hash, flags the entity again and records the line as `stale`. If the input can no longer be built (it is now invalid), the rebuilt hash is null: Helix stores the null hash, clears `hawk_processing_needed` and records the line as `stale`. The sweep skips that entity until its input is valid again.

### Batching and timing

- Hawk has at most one bulk-edit call in flight at a time (a Postgres advisory lock shared by all Hawk processes).
- Helix runs one HULK import at a time. Bulk edits share this lock with every other HULK import, so Hawk's own previous write keeps Helix busy until its import finishes. A PENDING run older than 5 minutes does not block new runs. A busy answer is normal: the entities stay ready for the next try, and it never counts against them.
- Size: one bulk edit holds at most `HAWK_WRITEBACK_MAX_ENTITIES` (2000) entities and the size cap in bytes, measured as UTF-8 JSONL without ASCII escaping. The size cap is `HAWK_WRITEBACK_MAX_BYTES` (8000000), or a lower cap Hawk learned from a refusal. An entity whose line is over `HAWK_WRITEBACK_MAX_BYTES` on its own fails in Hawk without being sent; an entity whose line is over a learned cap only is sent alone.
- Too large: when Helix or a proxy refuses a bulk edit of several entities as too large, Hawk sets its size cap to half that file's bytes for 24 hours and stops the flush or priority write. The entities stay ready, and the next try builds smaller bulk edits. A refusal of a single entity fails that entity in Hawk, and the cap stays. A too-large refusal never counts as busy or as a failed write. Entities that fail as too large in one flush or priority write make one Sentry event with their count. The status page shows the size cap and whether it was learned.
- Flush: runs every `HAWK_WRITEBACK_INTERVAL_MINUTES` (5). It writes ready priority entities first (those whose write task was lost or ran out of tries), then ready background entities. It writes one bulk edit at a time, each of one job's oldest ready entities of one queue, within the size caps. The next bulk edit is for the job with the oldest ready entity, until nothing is ready. A busy Helix ends the flush (the status page shows `deferred: helix busy`), and so do a too-large refusal (`deferred: helix refused size, cap lowered to <n> bytes`) and a failed write; the rest waits for the next flush. The status page also counts the entities a flush failed as too large. A flush that finds another write in flight is skipped.
- Priority: results are written as soon as they are ready, one bulk edit per job, split by the same entity and byte caps. Each bulk edit is built from the entities that are newest when it is sent. When a priority write stops on a Helix refusal after at least one bulk edit went out, Hawk queues a fresh write of the remaining entities 30 seconds later, and that write starts with a full set of tries. A write that sends nothing before a busy Helix, a too-large refusal, a failed write or another write in flight retries after 30, 60, 120 and 240 seconds. After `HAWK_WRITEBACK_MAX_ATTEMPTS` (5) tries the task stops, and the next flush writes the entities.
- Failed writes: a failed write (any refusal other than busy or size) counts against each priority entity in it. A priority entity in `HAWK_WRITEBACK_MAX_ATTEMPTS` (5) failed writes is marked failed in Hawk. Failed writes do not count against background entities; they wait for the next flush.
- Latest push wins: per job and entity, Hawk writes only the newest ready result, and never a result older than one already written. Hawk marks such older results superseded.
- Throughput: Hawk writes at most one bulk edit per Helix import cycle, because its previous import keeps Helix busy. With a 5 minute flush interval, a backlog of background results drains at about one chunk of up to 2000 entities per flush, or per Helix import if imports take longer.
- Expiry: any result, background or priority, not written within `HAWK_READY_MAX_AGE_HOURS` (24) is marked failed in Hawk and reported to Sentry. The entity stays flagged in Helix and is resent.
- An entity marked failed in Hawk is not written. It stays flagged in Helix and its request count rises on each resend.

## 6. Run and status pages

Staff only: a Hawk user with `is_staff` logs in through Django admin (`/admin/`). Other visitors are sent to the admin login.

| Page | Shows |
| --- | --- |
| `/runs/` | Runs, newest first, with entity counts per status. |
| `/runs/?helix_id=<id>[&job=<name>]` | Runs containing that Helix id. Without a job the id matches entities of any type (a FigureLocation and an Event can share an id); a job narrows it to that job's runs. |
| `/runs/<run uuid>/` | One run (the `run_url` of a push): each entity's status, request count, `HulkBulkImport` id, job version, cache hit and failure reason. |
| `/runs/<run uuid>/?helix_id=<id>` | The run's entities with that Helix id. |
| `/status/` | Queue counts per status and background fill, per-job counts, concurrency and version, table sizes, database size, oldest ready age, last flush, write-back size cap. |

`run_url` is `HAWK_PUBLIC_URL` + `/runs/<run uuid>/`.

## 7. Hawk settings

Environment variables of the Hawk deployment that change this contract's behavior.

| Variable | Default | Meaning |
| --- | --- | --- |
| `HAWK_PUBLIC_URL` | `APP_DOMAIN` | Base of `run_url`. |
| `HAWK_BACKGROUND_QUEUE_LIMIT` | 5000 | Most queued background entities; a push beyond it gets 429. |
| `HAWK_CACHE_TTL_DAYS` | 30 | Days a job result stays in the result cache. |
| `HAWK_MAX_CLAIM_ATTEMPTS` | 3 | Worker claims of one entity before it fails in Hawk. |
| `HAWK_HELIX_WRITER` | `fake` | `fake` records writes in memory and never calls Helix; `pyhelix` writes to Helix. |
| `HELIX_BASE_DOMAIN`, `HELIX_EMAIL`, `HELIX_PASSWORD` | empty | Helix API base URL and Hawk's Helix account; required with `pyhelix`. |
| `HAWK_WRITEBACK_INTERVAL_MINUTES` | 5 | Minutes between background flushes. |
| `HAWK_WRITEBACK_MAX_ENTITIES` | 2000 | Most entities in one bulk edit, 1 to 5000 (Helix's default `HULK_BULK_EDIT_MAX_LINES`). Must not exceed Helix's configured value (section 9). |
| `HAWK_WRITEBACK_MAX_BYTES` | 8000000 | Most bytes in one bulk edit file, as UTF-8 JSONL without ASCII escaping, 1 to 10485760 (Helix's default `HULK_BULK_EDIT_MAX_BYTES`). Must not exceed Helix's configured value (section 9). |
| `HAWK_WRITEBACK_MAX_ATTEMPTS` | 5 | Failed writes (not busy answers) of a priority entity before it fails; also the tries of one priority write task. |
| `HAWK_READY_MAX_AGE_HOURS` | 24 | Hours a result may wait for its write-back before it fails. |
| `HAWK_MOCK_DELAY_SECONDS`, `HAWK_MOCK_FAILURE_RATE` | 0, 0 | Mocked jobs only: sleep per entity, and share of entities that fail. |

Per-job limits (push maximum, batch size, concurrency) are in the job registry (`apps/jobs/`), not settings.

## 8. Helix requirements

- [ ] `triggerHulkBulkEdit(data: HulkBulkEditInputType!)` as in section 5, with `name`, `triggerAction` and an `editFile` upload.
- [ ] `HulkBulkImport.trigger_action` with `fill_pcode`, `fill_event_narrative` and, with E12, `fill_public_figure_analysis`, sent as the enum values `FILL_PCODE`, `FILL_EVENT_NARRATIVE` and `FILL_PUBLIC_FIGURE_ANALYSIS`.
- [ ] Field allowlist per trigger action: the job's output fields plus `hawk_processing_needed` and `hawk_version`. A line with a field off the list is rejected on its own (section 5, per-line outcomes).
- [ ] `hawk_version`: nullable integer on Event, FigureLocation and (with E12) Report. Null means Hawk never wrote the entity.
- [ ] `hawk_processing_needed` on Report (E12), so the PFA write-back can clear it like the other two jobs.
- [ ] Stale check per entity: lock the entity row, rebuild the hash of its current input, and compare it with the preconditions in the same transaction as the write. On a mismatch, reject the entity as stale and leave `hawk_processing_needed` set, unless the input can no longer be built (section 5, per-line outcomes).
- [ ] A Hawk write does not change `modified_at`.
- [ ] The mutation returns the `HulkBulkImport` id in `result.id`.
- [ ] Per-entity outcome recorded in the run's files (A3.2.7): `written`, `unchanged`, `run_skipped`, or one of the failures in section 5.
- [ ] A Helix account for Hawk, with permission for the bulk edit and its trigger actions only (section 9). Hawk does not use the internal bot's account.
- [ ] Sweep batch size at most the job's push maximum (1000 for `fill_pcode`, 100 for `fill_event_narrative`).
- [ ] Resend threshold greater than Hawk's queue time plus the flush interval (5 minutes) plus the HULK run time. Otherwise healthy entities are resent while still queued in Hawk. Values depend on OD-40.
- [ ] Re-triggering after a job version bump is manual: scripts or SQL that set `hawk_processing_needed = true` where `hawk_version` is below the version from `GET /api/v1/jobs/`. The normal sweep then resends them. Reports are not swept, so for PFA the version only informs release preparation.

## 9. Deploying the pair

Hawk's Helix account (for the write-back):

- Create it on Helix with `./manage.py create_hawk_user --password-env HAWK_HELIX_PASSWORD`. The email comes from Helix's `HAWK_BOT_EMAIL`. The account holds the bulk-edit permissions only.
- In Hawk, set `HAWK_HELIX_WRITER=pyhelix`, `HELIX_BASE_DOMAIN=<Helix API base URL>`, `HELIX_EMAIL=<hawk bot email>` and `HELIX_PASSWORD` to the same password. Hawk does not start with `pyhelix` while any of the three is empty.
- Hawk logs in by email, so changing the account's email breaks Hawk's login until it is set back.
- `HELIX_BASE_DOMAIN` must be under Helix's `SESSION_COOKIE_DOMAIN`. Otherwise the login cookie is not sent back and every write fails as unauthenticated. Helix exempts `/graphql` from CSRF checks, so `CSRF_COOKIE_DOMAIN` does not matter here.
- Hawk's caps must not exceed Helix's configured limits: `HAWK_WRITEBACK_MAX_ENTITIES` at most Helix's `HULK_BULK_EDIT_MAX_LINES`, and `HAWK_WRITEBACK_MAX_BYTES` at most its `HULK_BULK_EDIT_MAX_BYTES`. Hawk's settings check only Helix's defaults (5000 lines, 10485760 bytes). With a Helix line limit below `HAWK_WRITEBACK_MAX_ENTITIES`, Helix accepts a larger bulk edit, then fails the run with nothing applied, and Hawk marks the entities sent because it does not poll the run. A byte limit below Hawk's is safe but slower: Helix refuses the file and Hawk lowers its size cap.

Helix's push to Hawk:

- Create Helix's ApiClient on Hawk with `create_api_client --token-env` (section 2).
- In Helix, set `HAWK_INTEGRATION_ENABLED=true`, `HAWK_API_URL` (Hawk's base URL) and `HAWK_API_TOKEN` (that token). Helix pushes nothing while `HAWK_INTEGRATION_ENABLED` is false.

When Hawk's `openapi.json` changes, Helix copies it to `apps/hawk/client/openapi.json` and runs `apps/hawk/client/regen.sh` (section 1).

## 10. Open decisions

| Decision | Affects | State in Hawk |
| --- | --- | --- |
| OD-34: narrative inputs | `fill_event_narrative` input fields | Provisional. |
| OD-35: PFA inputs | `fill_public_figure_analysis` input fields | Provisional. |
| OD-40: speeds and limits | Push maximums, background queue limit, Hawk batch size and concurrency, flush interval; Helix sweep batch size, frequency, resend threshold, alert limit | Current values are defaults. |

When OD-34 or OD-35 is decided, Hawk updates the input model and `openapi.json`, and Helix regenerates its models.
