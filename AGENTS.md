# hawk-server

Processing service that runs IDMC data-team jobs. Django, REST API for machines, GraphQL API for the UI, Celery workers.

blueprint: django-v0.1.0-dev1

## Stack

- Python and Django LTS, dependencies managed with uv.
- PostgreSQL with PostGIS (GeoDjango); Dragonfly (Redis protocol) for the cache and the Celery broker.
- REST API for machine clients (Helix) with django-ninja under `/api/v1/`, bearer token per `ApiClient`.
- GraphQL API for the UI with strawberry-graphql-django. Both are served by gunicorn with uvicorn workers.
- Celery on two queues, each with its own workers: `jobs` (queue drains, which run the data-team jobs) and `default` (periodic tasks, Helix write-backs). Beat sends the periodic tasks. To pause processing, scale the `jobs` worker Deployment to 0 (`docker compose stop worker-jobs` locally): pushes are still accepted and queued, and a worker that stops finishes its batch and leaves the rest queued. A stopping `jobs` worker gets 120 s for its batch (`terminationGracePeriodSeconds` in helm, `stop_grace_period` in compose, where `run_celery_dev` passes SIGTERM to the worker and waits for it).
- S3 storage through django-storages: `media` bucket private (presigned URLs), `static` bucket public read. SeaweedFS stands in for S3 locally.
- Sentry for errors (an empty `SENTRY_DSN` skips it).
- Helm chart `hawk-helm` built on `banjo-helm`, published with the image to `ghcr.io/idmc-labs` by `toggle-corp/banjo-action`.

Components used: core, storage, celery, sentry, helm, ci. Skipped: email (the project sends no email).

Open items before production: [`CHECKLIST.md`](CHECKLIST.md).

## Layout

```
main/                 settings, urls, asgi, wsgi, celery, cronjobs (beat schedule), sentry, logging, api.py (NinjaAPI), api_errors.py (error response schemas), graphql/ (schema), testing.py, tests/
apps/users/           custom User (email login), session auth mutations, UserMeType (session user) and UserType (masked email), admin
apps/common/          graphql_schema, openapi_schema and run_celery_dev management commands, PostGIS extension migration
apps/api_clients/     ApiClient (REST API bearer tokens), ninja auth, admin, create_api_client command
apps/jobs/            job registry (one module per job: pydantic input, preconditions and output models), JOB_VERSIONS, mocks/ (stand-ins for the data-team package), GET /api/v1/jobs/
apps/runs/            Run, RunEntity (Postgres queue of record), EntityRequestCount; push routes POST /api/v1/push/<job>/ generated from the job registry; drain (claim, run, fence check, reaper), job result cache, advisory lock connection, write-back to Helix (background flush, priority write), staff pages `/runs/` and `/status/` (Django templates, admin login), purge_runs command
apps/helix/           HelixWriter (Helix bulk edits): fake (in memory, the default) and pyhelix (GraphQL over httpx), chosen by HAWK_HELIX_WRITER
docs/                 helix-contract.md: push API, write-back and Helix requirements, for Helix developers
scripts/              prod/run_web.sh (image, helm), dev/run_{web,worker,beat}.sh (compose only), run_tests.sh (CI and local)
helm/                 chart: values.yaml, values/operators/dragonfly.yaml and values/traefik.yaml (every target), one overlay per target (values/alpha.yaml tc-talos alpha, values/aws.yaml AWS), tests/, snapshots/, update-snapshots.sh
fugit/                git submodule; helm/update-snapshots.sh calls its snapshot script
.github/workflows/    ci.yml (pull requests), helm-publish.yml (publish image and chart)
ci-share/             CI GraphQL and OpenAPI check output, only .gitignore committed
schema.graphql        committed GraphQL schema
openapi.json          committed OpenAPI schema of the REST API
```

## Rules

1. Settings live in one file, `main/settings.py`. Its first statement after imports is `env = environ.Env(...)`, which declares every environment variable with its type and, if optional, its default. Read values with typed accessors (`env.str`, `env.bool`, `env.int`, `env.list`). Add no settings modules per environment.
2. A new environment variable goes in `environ.Env(...)`, in the `x-server` `environment` block of `docker-compose.yml` when local dev needs a value, and in `helm/values.yaml` (or the deployment Secret, for secrets) when deployments need it.
3. No `.env.sample`. Local defaults live in the `x-server` `environment` block of `docker-compose.yml`, each written `${KEY:-default}`, or `${KEY-default}` when an empty value means something (an empty `SENTRY_DSN` turns Sentry off). The shell or a gitignored `.env` overrides any of them; a literal value would ignore `.env`. Other services that need the same setting (`db`, `s3`) read the same variable.
4. Dependencies are managed with uv, with `[tool.uv] package = false`. `uv.lock` is committed and every install uses `--locked`.
5. `banjo_utils.health.HealthProbeMiddleware` is the first entry in `MIDDLEWARE`.
6. Wait for backing services with `./manage.py wait_for_resources` and always pass explicit flags (`--db`, `--cache`, `--celery-broker`, `--s3`), one per service the process uses. Never call it without flags. The `docker__wait_cmd` input in both workflows and the helm `wait-for-resources` hook match the line in `scripts/prod/run_web.sh`.
7. The UI API is GraphQL (strawberry-graphql-django). `schema.graphql` is committed; regenerate it with `./manage.py graphql_schema` after any schema change. `main/tests/test_schema.py` and CI fail when it is stale. The machine API is REST (django-ninja, `main/api.py`, `/api/v1/`); `openapi.json` is committed the same way (`./manage.py openapi_schema`, `main/tests/test_openapi.py`).
8. Migrations are committed. `./manage.py makemigrations --check --dry-run` must report no changes. A migration that adds a geometry field depends on `("common", "0001_postgis")`, which creates the PostGIS extension.
9. Tests use pytest-django and live in `test_*.py` files. Test classes that use the database or the GraphQL client extend `main.testing.TestCase`.
10. Containers run as UID 1000, never root. On GitHub Actions compose runs them as the runner UID 1001 (`user: ${GITHUB_ACTIONS:+1001:1001}` in `x-server`), because the runner owns the checkout.
11. Pin exact versions. When a version appears in more than one file, change every copy in the same commit. Versions are pinned in:
    - `pyproject.toml` and `uv.lock`: Python dependencies, banjo-utils git tag. `.python-version`: Python.
    - `Dockerfile`: uv and the Python base image. The GDAL, GEOS and PROJ package names carry library versions of the base image's Debian release; update them when that release changes.
    - `docker-compose.yml`: PostgreSQL with PostGIS (`postgis/postgis` tag: PostgreSQL major and PostGIS minor, for example `18-3.6`), Dragonfly, SeaweedFS. `helm/values/operators/dragonfly.yaml` pins the same Dragonfly version.
    - `helm/Chart.yaml` and `helm/Chart.lock`: banjo-helm.
    - `.github/workflows/*.yml`: banjo-action ref and `helm__version`, which must match the `alpine/helm` tag in the commands below. A helm patch release can change snapshot whitespace.
    - `.pre-commit-config.yaml`: hook revs (the `uv-pre-commit` rev matches the uv version in `Dockerfile`; the ruff and pyright revs match their `dev` group pins in `pyproject.toml`).
    - `.gitmodules`: fugit branch (tag). After changing it, run `./fugit/scripts/sub-module-sync.sh` (named in the first line of `.gitmodules`) and commit `fugit`.
12. Process scripts: `scripts/prod/` holds the entrypoints the image and Kubernetes run (`run_web.sh`: image `CMD`, helm `api.command`), `scripts/dev/` the ones only `docker-compose.yml` runs (`run_web.sh`, `run_worker.sh`, `run_beat.sh`), and `scripts/run_tests.sh` runs the tests in CI and locally. Kubernetes runs `celery -A main worker -l INFO` and `celery -A main beat -l INFO` from `helm/values.yaml`. Nothing outside compose runs a `scripts/dev/` script.
13. No git hooks are installed. Run pre-commit by hand before committing (command below). CI runs pre-commit, and its commit lint fails a pull request with a `fixup!`, `amend!` or `squash!` subject or a commit message that is not Conventional Commits (`cz check`).
14. Record every deviation from these rules, and every skipped component, with its reason in this file.

## Commands

Run from the repo root. After cloning, run `git submodule update --init` (fugit).

| Task | Command |
| --- | --- |
| Build images | `docker compose build` |
| Migrate (on a fresh database, before `docker compose up`: the first start and after `docker compose down -v`; worker and beat do not wait for migrations) | `docker compose run --rm web ./manage.py migrate` |
| Start the stack | `docker compose up` |
| New migrations | `docker compose run --rm web ./manage.py makemigrations` |
| Tests | `docker compose run --rm web pytest` |
| Regenerate `schema.graphql` | `docker compose run --rm web ./manage.py graphql_schema` |
| Regenerate `openapi.json` | `docker compose run --rm web ./manage.py openapi_schema` |
| Create an API client (Helix); prints a generated token once, or reads it from `--token-env VAR` | `docker compose run --rm web ./manage.py create_api_client --name helix` |
| Delete finished runs (all entities sent, failed or superseded) older than N days; request counts and the result cache stay | `docker compose run --rm web ./manage.py purge_runs --older-than-days 90 --dry-run` (without `--dry-run` to delete) |
| Lint, format, type check (stage new files first: pre-commit skips untracked files) | `uv run pre-commit run --all-files` |
| Run one linter on any path (same versions as the hooks) | `uv run ruff check`, `uv run ruff format --check`, `uv run pyright` |
| Check the branch's commit messages before pushing (Conventional Commits, as the CI commit lint does) | `uvx --from commitizen cz check --rev-range origin/develop..HEAD` |
| Build helm dependencies (once, into the ignored `helm/charts/`) | `docker run --rm -v "$PWD":/src -w /src/helm -e HOME=/tmp --user "$(id -u):$(id -g)" alpine/helm:4.2.4 dependency build .` |
| Helm snapshot check | `docker run --rm -v "$PWD":/src -w /src/helm -e HOME=/tmp --user "$(id -u):$(id -g)" --entrypoint ./update-snapshots.sh alpine/helm:4.2.4 --check-diff-only` |
| Regenerate helm snapshots (after any `helm/` change) | the snapshot check command without `--check-diff-only` |
| Scan the git history for secrets (expect `no leaks found`) | `docker run --rm -v "$PWD":/repo -w /repo --user "$(id -u):$(id -g)" ghcr.io/gitleaks/gitleaks:v8.30.1 git --redact -v .` |
| Lint workflows | `docker run --rm -v "$PWD":/repo -w /repo rhysd/actionlint:1.7.12 .github/workflows/ci.yml .github/workflows/helm-publish.yml` |

## CI and releases

- `ci.yml` runs on pull requests: commit lint, pre-commit, image build, migration check, GraphQL schema check, tests, OpenAPI schema check, helm lint and snapshot check. Nothing is pushed.
- `helm-publish.yml` runs on pushes to `develop` and `project/*`, on `v*.*.*` tags and by hand (`gh workflow run helm-publish.yml --ref` with a branch or tag). It pushes the image `ghcr.io/idmc-labs/hawk-server` and the chart `oci://ghcr.io/idmc-labs/hawk-helm`; a branch with a `/` publishes `hawk-server-dev` and `hawk-dev-helm` instead. A tag also creates the GitHub Release.
- `develop` is the default branch. Commits follow Conventional Commits.

## Deviations

- PostGIS (GeoDjango): database engine `django.contrib.gis.db.backends.postgis`, GDAL, GEOS and PROJ runtime libraries in `Dockerfile`, and the `common.0001_postgis` extension migration (rule 8).
- `docker-compose.yml` pins the PostgreSQL major and PostGIS minor (`postgis/postgis:18-3.6`) instead of an exact PostgreSQL version: the PostGIS image publishes no tag with the PostgreSQL minor version.
- REST API (django-ninja) beside GraphQL: Helix calls Hawk machine to machine (push jobs, read job versions) with a bearer token, which fits plain HTTP routes and an OpenAPI contract better than GraphQL. GraphQL stays the API for the UI. banjo-action's OpenAPI check runs drf-spectacular, so the workflows check `openapi.json` in a post-test extra step instead.
- Helm targets: tc-talos alpha (`values/alpha.yaml`) and AWS EKS with RDS (`values/aws.yaml`). No tc-talos prod target (`values/operators/cnpg.yaml`): hawk does not deploy there, and its CloudNativePG PostgreSQL image has no PostGIS.
