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
main/                 settings, urls, asgi, wsgi, celery, sentry, graphql/ (schema), testing.py, tests/
apps/users/           custom User (email login), session auth mutations, admin
apps/common/          graphql_schema management command, PostGIS extension migration
apps/notes/           placeholder app (model, GraphQL, notes-count periodic task); remove when the first own app lands
scripts/              run_web.sh, run_worker.sh, run_beat.sh, run_tests.sh
helm/                 chart: values.yaml, values/{operators,alpha}.yaml, tests/, snapshots/, update-snapshots.sh
fugit/                git submodule; helm/update-snapshots.sh calls its snapshot script
.github/workflows/    ci.yml (pull requests), helm-publish.yml (publish image and chart)
ci-share/             CI GraphQL check output, only .gitignore committed
schema.graphql        committed GraphQL schema
```

## Rules

1. Settings live in one file, `main/settings.py`. Its first statement after imports is `env = environ.Env(...)`, which declares every environment variable with its type and, if optional, its default. Read values with typed accessors (`env.str`, `env.bool`, `env.int`, `env.list`). Add no settings modules per environment.
2. A new environment variable goes in `environ.Env(...)`, in the `x-server` `environment` block of `docker-compose.yml` when local dev needs a value, and in `helm/values.yaml` (or the deploy Secret, for secrets) when deployments need it.
3. No `.env.sample`. Local defaults live in the `x-server` `environment` block of `docker-compose.yml`. A gitignored `.env` overrides them.
4. Dependencies are managed with uv, with `[tool.uv] package = false`. `uv.lock` is committed and every install uses `--locked`.
5. `banjo_utils.health.HealthProbeMiddleware` is the first entry in `MIDDLEWARE`.
6. Wait for backing services with `./manage.py wait_for_resources` and always pass explicit flags (`--db`, `--cache`, `--celery-broker`, `--s3`), one per service the process uses. Never call it without flags. The `docker__wait_cmd` input in both workflows matches the line in `scripts/run_web.sh`.
7. The API is GraphQL (strawberry-graphql-django). `schema.graphql` is committed; regenerate it with `./manage.py graphql_schema` after any schema change. `main/tests/test_schema.py` and CI fail when it is stale.
8. Migrations are committed. `./manage.py makemigrations --check --dry-run` must report no changes. A migration that adds a geometry field depends on `("common", "0001_postgis")`, which creates the PostGIS extension.
9. Tests use pytest-django and live in `test_*.py` files. Test classes that use the database or the GraphQL client extend `main.testing.TestCase`.
10. Containers run as UID 1000, never root. On GitHub Actions compose runs them as the runner UID 1001 (`user: ${GITHUB_ACTIONS:+1001:1001}` in `x-server`), because the runner owns the checkout.
11. Pin exact versions. When a version appears in more than one file, change every copy in the same commit. Versions are pinned in:
    - `pyproject.toml` and `uv.lock`: Python dependencies, banjo-utils git tag. `.python-version`: Python.
    - `Dockerfile`: uv and the Python base image. The GDAL, GEOS and PROJ package names carry library versions of the base image's Debian release; update them when that release changes.
    - `docker-compose.yml`: PostgreSQL with PostGIS (`postgis/postgis:<postgres major>-<postgis minor>`), Dragonfly, SeaweedFS. `helm/values/operators.yaml` pins the same PostgreSQL major and Dragonfly version.
    - `helm/Chart.yaml` and `helm/Chart.lock`: banjo-helm.
    - `.github/workflows/*.yml`: banjo-action ref and `helm__version`, which must match the `alpine/helm` tag in the commands below. A helm patch release can change snapshot whitespace.
    - `.pre-commit-config.yaml`: hook revs (the `uv-pre-commit` rev matches the uv version in `Dockerfile`).
    - `.gitmodules`: fugit branch (tag).
12. No git hooks are installed. Run pre-commit by hand before committing. CI runs pre-commit and lints commit messages (Conventional Commits).

## Commands

Run from the repo root. After cloning, run `git submodule update --init` (fugit).

| Task | Command |
| --- | --- |
| Build images | `docker compose build` |
| Start the stack | `docker compose up` |
| Migrate (also after the first `up` on a fresh database) | `docker compose run --rm web ./manage.py migrate` |
| New migrations | `docker compose run --rm web ./manage.py makemigrations` |
| Tests | `docker compose run --rm web pytest` |
| Regenerate `schema.graphql` | `docker compose run --rm web ./manage.py graphql_schema` |
| Lint, format, type check (stage new files first: pre-commit skips untracked files) | `uv run pre-commit run --all-files` |
| Build helm dependencies (once, into the ignored `helm/charts/`) | `docker run --rm -v "$PWD":/src -w /src/helm -e HOME=/tmp --user "$(id -u):$(id -g)" alpine/helm:4.2.4 dependency build .` |
| Helm snapshot check | `docker run --rm -v "$PWD":/src -w /src/helm -e HOME=/tmp --user "$(id -u):$(id -g)" --entrypoint ./update-snapshots.sh alpine/helm:4.2.4 --check-diff-only` |
| Regenerate helm snapshots (after any `helm/` change) | the snapshot check command without `--check-diff-only` |
| Lint workflows | `docker run --rm -v "$PWD":/repo -w /repo rhysd/actionlint:1.7.12 .github/workflows/ci.yml .github/workflows/helm-publish.yml` |

## CI and releases

- `ci.yml` runs on pull requests: commit lint, pre-commit, image build, migration check, GraphQL schema check, tests, helm lint and snapshot check. Nothing is pushed.
- `helm-publish.yml` runs on pushes to `develop` and `project/*`, on `v*.*.*` tags and by hand. It pushes the image `ghcr.io/idmc-labs/hawk-server` and the chart `oci://ghcr.io/idmc-labs/hawk-helm`; a tag also creates the GitHub Release.
- `develop` is the default branch. Commits follow Conventional Commits.
