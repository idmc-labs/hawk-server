# hawk-server

Processing service that runs IDMC data-team jobs. Django, GraphQL API, Celery workers.

blueprint: django-v0.1.0-dev0

## Stack

- Python and Django LTS, dependencies managed with uv.
- PostgreSQL with PostGIS (GeoDjango); Dragonfly (Redis protocol) for the cache and the Celery broker.
- GraphQL API with strawberry-graphql-django, served by gunicorn with uvicorn workers.
- Celery worker and beat for jobs and periodic tasks.
- S3 storage through django-storages: `media` bucket private (presigned URLs), `static` bucket public read. SeaweedFS stands in for S3 locally.
- Sentry for errors (an empty `SENTRY_DSN` skips it).
- Helm chart `hawk-helm` built on `banjo-helm`, published with the image to `ghcr.io/idmc-labs` by `toggle-corp/banjo-action`.

Components used: core, storage, celery, sentry, helm, ci. Skipped: email (the project sends no email).

Open items before production: [`CHECKLIST.md`](CHECKLIST.md).

## Layout

```
main/                 settings, urls, asgi, wsgi, celery, cronjobs (beat schedule), sentry, logging, graphql/ (schema), testing.py, tests/
apps/users/           custom User (email login), session auth mutations, UserMeType (session user) and UserType (masked email), admin
apps/common/          graphql_schema and run_celery_dev management commands, PostGIS extension migration
apps/notes/           placeholder app (model, GraphQL, notes-count periodic task); remove when the first own app lands
scripts/              prod/run_web.sh (image, helm), dev/run_{web,worker,beat}.sh (compose only), run_tests.sh (CI and local)
helm/                 chart: values.yaml, values/operators/dragonfly.yaml and values/traefik.yaml (every target), one overlay per target (values/alpha.yaml tc-talos alpha, values/aws.yaml AWS), tests/, snapshots/, update-snapshots.sh
fugit/                git submodule; helm/update-snapshots.sh calls its snapshot script
.github/workflows/    ci.yml (pull requests), helm-publish.yml (publish image and chart)
ci-share/             CI GraphQL check output, only .gitignore committed
schema.graphql        committed GraphQL schema
```

## Rules

1. Settings live in one file, `main/settings.py`. Its first statement after imports is `env = environ.Env(...)`, which declares every environment variable with its type and, if optional, its default. Read values with typed accessors (`env.str`, `env.bool`, `env.int`, `env.list`). Add no settings modules per environment.
2. A new environment variable goes in `environ.Env(...)`, in the `x-server` `environment` block of `docker-compose.yml` when local dev needs a value, and in `helm/values.yaml` (or the deployment Secret, for secrets) when deployments need it.
3. No `.env.sample`. Local defaults live in the `x-server` `environment` block of `docker-compose.yml`, each written `${KEY:-default}`, or `${KEY-default}` when an empty value means something (an empty `SENTRY_DSN` turns Sentry off). The shell or a gitignored `.env` overrides any of them; a literal value would ignore `.env`. Other services that need the same setting (`db`, `s3`) read the same variable.
4. Dependencies are managed with uv, with `[tool.uv] package = false`. `uv.lock` is committed and every install uses `--locked`.
5. `banjo_utils.health.HealthProbeMiddleware` is the first entry in `MIDDLEWARE`.
6. Wait for backing services with `./manage.py wait_for_resources` and always pass explicit flags (`--db`, `--cache`, `--celery-broker`, `--s3`), one per service the process uses. Never call it without flags. The `docker__wait_cmd` input in both workflows and the helm `wait-for-resources` hook match the line in `scripts/prod/run_web.sh`.
7. The API is GraphQL (strawberry-graphql-django). `schema.graphql` is committed; regenerate it with `./manage.py graphql_schema` after any schema change. `main/tests/test_schema.py` and CI fail when it is stale.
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
13. No git hooks are installed. Run pre-commit by hand before committing (command below). CI runs pre-commit; its commit lint blocks only `fixup!`, `amend!` and `squash!` subjects, so check the Conventional Commits format by hand with the `commitizen` hook (command below).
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
| Lint, format, type check (stage new files first: pre-commit skips untracked files) | `uv run pre-commit run --all-files` |
| Run one linter on any path (same versions as the hooks) | `uv run ruff check`, `uv run ruff format --check`, `uv run pyright` |
| Check the last commit message (Conventional Commits) | `msg=$(git rev-parse --git-path COMMIT_EDITMSG) && git log -1 --format=%B > "$msg" && uv run pre-commit run commitizen --hook-stage commit-msg --commit-msg-filename "$msg"` |
| Build helm dependencies (once, into the ignored `helm/charts/`) | `docker run --rm -v "$PWD":/src -w /src/helm -e HOME=/tmp --user "$(id -u):$(id -g)" alpine/helm:4.2.4 dependency build .` |
| Helm snapshot check | `docker run --rm -v "$PWD":/src -w /src/helm -e HOME=/tmp --user "$(id -u):$(id -g)" --entrypoint ./update-snapshots.sh alpine/helm:4.2.4 --check-diff-only` |
| Regenerate helm snapshots (after any `helm/` change) | the snapshot check command without `--check-diff-only` |
| Scan the git history for secrets (expect `no leaks found`) | `docker run --rm -v "$PWD":/repo -w /repo --user "$(id -u):$(id -g)" ghcr.io/gitleaks/gitleaks:v8.30.1 git --redact -v .` |
| Lint workflows | `docker run --rm -v "$PWD":/repo -w /repo rhysd/actionlint:1.7.12 .github/workflows/ci.yml .github/workflows/helm-publish.yml` |

## CI and releases

- `ci.yml` runs on pull requests: commit lint, pre-commit, image build, migration check, GraphQL schema check, tests, helm lint and snapshot check. Nothing is pushed.
- `helm-publish.yml` runs on pushes to `develop` and `project/*`, on `v*.*.*` tags and by hand (`gh workflow run helm-publish.yml --ref` with a branch or tag). It pushes the image `ghcr.io/idmc-labs/hawk-server` and the chart `oci://ghcr.io/idmc-labs/hawk-helm`; a branch with a `/` publishes `hawk-server-dev` and `hawk-dev-helm` instead. A tag also creates the GitHub Release.
- `develop` is the default branch. Commits follow Conventional Commits.

## Deviations

- PostGIS (GeoDjango): database engine `django.contrib.gis.db.backends.postgis`, GDAL, GEOS and PROJ runtime libraries in `Dockerfile`, and the `common.0001_postgis` extension migration (rule 8).
- `docker-compose.yml` pins the PostgreSQL major and PostGIS minor (`postgis/postgis:18-3.6`) instead of an exact PostgreSQL version: the PostGIS image publishes no tag with the PostgreSQL minor version.
- Helm targets: tc-talos alpha (`values/alpha.yaml`) and AWS EKS with RDS (`values/aws.yaml`). No tc-talos prod target (`values/operators/cnpg.yaml`): hawk does not deploy there, and its CloudNativePG PostgreSQL image has no PostGIS.
- banjo-utils (`pyproject.toml` `rev`) and banjo-action (workflow `uses:` branch ref) point at unreleased commits with fixes hawk needs, instead of release tags, until those releases are out ([`CHECKLIST.md`](CHECKLIST.md)).
- `helm-publish.yml` also publishes from `feat/blueprint-setup` until the setup PR merges, to test publishing before merge ([`CHECKLIST.md`](CHECKLIST.md)).
