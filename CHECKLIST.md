# Before production

Open items from the project setup. Tick each one, or replace it with the reason it no longer applies.

## Code

- [ ] Worker sizing: `terminationGracePeriodSeconds: 120` and `--concurrency 2` for the `default` queue in `helm/values.yaml` are placeholders. Set the grace period from hawk's longest job and the concurrency from its CPU and memory use, then regenerate the helm snapshots.
- [ ] When the first own app lands, remove `apps/notes/`: its `INSTALLED_APPS` entry in `main/settings.py`, its query and mutation imports in `main/graphql/schema.py`, and the `notes-count` job in `main/cronjobs.py`. Then regenerate `schema.graphql` and the helm snapshots if they change, and run the tests.
- [ ] Setup PR only: remove the temporary `feat/blueprint-setup` trigger from `.github/workflows/helm-publish.yml` before merging. The triggers are `develop`, `project/*`, `v*.*.*` tags and `workflow_dispatch`; later changes are tested with `gh workflow run helm-publish.yml --ref` and the branch name.
- [ ] Helm targets: hawk deploys to tc-talos alpha and AWS (EKS + RDS). When the chart moves to those targets, drop the prod target: `values/operators.yaml` (CloudNativePG, whose PostgreSQL image has no PostGIS), `tests/prod.yaml` and `snapshots/prod.yaml`.

## GitHub (idmc-labs org admin)

- [x] `develop` exists and is the default branch.
- [ ] Actions policy allows the `toggle-corp/banjo-action` reusable workflow, `toggle-corp/commit-lint`, and the actions banjo-action calls (`actions/*`, `docker/*`, `azure/setup-helm`, `astral-sh/setup-uv`, `awalsh128/cache-apt-pkgs-action`, `orhun/git-cliff-action`, `softprops/action-gh-release`).
- [ ] Workflow token settings do not cap `GITHUB_TOKEN` below `contents: write` and `packages: write` for this repo (the publish workflow asks for both).
- [ ] After the first publish, make the image packages public: `ghcr.io/idmc-labs/hawk-server` (`develop` and tags) and `hawk-server-dev` (branches with a `/`, such as `project/*`).
- [ ] Chart packages `hawk-helm` and `hawk-dev-helm` (same split as the images): make them public, or give every cluster that deploys hawk pull credentials. Give this repo write access to the chart packages if the first publish does not link them.
- [ ] Optional: branch protection on `develop` requiring the `Commit Lint`, `Pre-Commit checks`, `Test` and `Validate Helm` checks.

## Every deployment

- [ ] Secret `extra-secrets` (name set by `extraSecretsName` in `helm/values.yaml`) with `DJANGO_SECRET_KEY`, `SENTRY_DSN`, and `AWS_S3_ACCESS_KEY_ID` and `AWS_S3_SECRET_ACCESS_KEY` when the target uses static keys. On alpha only `DJANGO_SECRET_KEY` is required.
- [ ] Sentry project for hawk-server; its DSN goes in `SENTRY_DSN`.
- [ ] Sentry alert rules for the issues of the Crons monitors, one per beat job, on targets where `SENTRY_MONITOR_CELERY_BEAT_TASKS` is not `false`.
- [ ] Ingress host in `app.api.ingress.host`, plus `app.api.ingress.className`. `APP_DOMAIN` is built from the host.
- [ ] PostgreSQL database with backups.
- [ ] PostGIS available on that database. `migrate` runs `CREATE EXTENSION IF NOT EXISTS postgis` (migration `common.0001_postgis`), which needs a role allowed to create the extension, unless it already exists.
- [ ] Dragonfly (or Redis) for the cache and the Celery broker.
- [ ] Two buckets: media (private, served through presigned URLs) and static (public read; the collect-static hook uploads to it). Add CORS only if a frontend fetches from them.
- [ ] First admin user: run `./manage.py createsuperuser` once in each environment.

## tc-talos alpha

- [ ] Deployment entry: chart `hawk-helm` (or `hawk-dev-helm` for a `project/*` build) at a target revision, value file `values/alpha.yaml`, `app.api.ingress.host` and `app.api.ingress.className: traefik`.
- [ ] Shared alpha dependencies enabled for hawk: a PostgreSQL database, Dragonfly, and MinIO with buckets `media` and `static` (anonymous download on `static`). No mail server.
- [ ] PostGIS on the shared alpha PostgreSQL: support unknown. Confirm the server has PostGIS installed and that hawk's role can create the extension (or have it created once in hawk's database) before the first alpha deploy.
- [ ] `extra-secrets` with `DJANGO_SECRET_KEY` (and `SENTRY_DSN` if alpha reports errors) in the alpha namespace, or chart `secrets` with `extraSecretsName: ""`.

## AWS (EKS + RDS)

- [ ] RDS: confirm the engine version and parameter group support PostGIS (`SELECT * FROM pg_available_extensions WHERE name = 'postgis'`).
- [ ] RDS: the extension migration needs a role with `rds_superuser`. Run `migrate` with such a role once, or create the extension by hand (`CREATE EXTENSION postgis;`) in hawk's database before the first deploy.
- [ ] Helm: add `values/aws.yaml` and drop the tc-talos prod (operators) values, test and snapshot when the AWS target lands in the chart.
- [ ] Cache and broker: Dragonfly operator in the cluster, with a Pod Identity service account for snapshots.
- [ ] S3: media (private) and static (public read) buckets; the app reaches them through Pod Identity (`serviceAccount.create: true`), no static keys.
- [ ] Secrets: an ExternalSecret in `extraManifests` builds the app Secret from SSM parameters (`DJANGO_SECRET_KEY`, `SENTRY_DSN`) and the RDS secret in Secrets Manager.
- [ ] Ingress: Traefik behind the Terraform-managed NLB; set the hawk host name.
- [ ] Chart source: ArgoCD pulls `hawk-helm` from `ghcr.io/idmc-labs` (see GitHub above).
- [ ] IDMC Terraform repo: add a module for hawk, modelled on helix-server's (RDS database, buckets and policies, Pod Identity associations, SSM parameters).
- [ ] IDMC ArgoCD repo: add the hawk application.
