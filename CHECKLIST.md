# Before production

Open items from the project setup. Tick each one, or replace it with the reason it no longer applies.

## Code

- [ ] Worker sizing: `terminationGracePeriodSeconds: 120` and `--concurrency 2` for the `default` and `jobs` queues in `helm/values.yaml` are placeholders. On SIGTERM a `jobs` worker finishes the batch it is running, so its grace period must cover the slowest job's `batch_size` entities. Set the concurrency from CPU and memory use and from the jobs' `concurrency` (a `jobs` worker slot beyond the sum of the jobs' concurrency stays idle), then regenerate the helm snapshots.
- [x] When the first own app lands, remove `apps/notes/`: its `INSTALLED_APPS` entry in `main/settings.py`, its query and mutation imports in `main/graphql/schema.py`, and the `notes-count` job in `main/cronjobs.py`. Then regenerate `schema.graphql` and the helm snapshots if they change, and run the tests.
- [x] Setup PR only: remove the temporary `feat/blueprint-setup` trigger from `.github/workflows/helm-publish.yml` before merging. The triggers are `develop`, `project/*`, `v*.*.*` tags and `workflow_dispatch`; later changes are tested with `gh workflow run helm-publish.yml --ref` and the branch name.
- [x] Switch banjo-utils (`pyproject.toml` rev) and banjo-action (workflow refs) back to release tags once their releases are out.

## GitHub (idmc-labs org admin)

- [x] `develop` exists and is the default branch.
- [ ] Actions policy allows the `toggle-corp/banjo-action` reusable workflow, `toggle-corp/commit-lint`, and the actions banjo-action calls (`actions/*`, `docker/*`, `azure/setup-helm`, `astral-sh/setup-uv`, `awalsh128/cache-apt-pkgs-action`, `taiki-e/install-action`, `orhun/git-cliff-action`, `softprops/action-gh-release`).
- [ ] Workflow token settings do not cap `GITHUB_TOKEN` below `contents: write` and `packages: write` for this repo (the publish workflow asks for both).
- [ ] After the first publish, make the image packages public: `ghcr.io/idmc-labs/hawk-server` (`develop` and tags) and `hawk-server-dev` (branches with a `/`, such as `project/*`).
- [ ] Chart packages `hawk-helm` and `hawk-dev-helm` (same split as the images): make them public, or give every cluster that deploys hawk pull credentials. Give this repo write access to the chart packages if the first publish does not link them.
- [ ] Optional: branch protection on `develop` requiring the `Commit Lint`, `Pre-Commit checks`, `Test` and `Validate Helm` checks.

## Every deployment

- [ ] Secret `extra-secrets` (named by `extraSecretsName`: in the deploy values on tc-talos, in `helm/values/aws.yaml` on AWS) with `DJANGO_SECRET_KEY` and `SENTRY_DSN`. On alpha only `DJANGO_SECRET_KEY` is required. Neither target puts S3 keys there: alpha reads them from `minio-s3-credential`, AWS uses Pod Identity.
- [ ] Sentry project for hawk-server; its DSN goes in `SENTRY_DSN`.
- [ ] Sentry alert rules for the issues of the Crons monitors, one per beat job, on targets where `SENTRY_MONITOR_CELERY_BEAT_TASKS` is not `false`.
- [ ] Ingress host in `app.api.ingress.host` (`helm/values/traefik.yaml` sets the class). `APP_DOMAIN` is built from the host.
- [ ] PostgreSQL database with backups.
- [ ] PostGIS available on that database. `migrate` runs `CREATE EXTENSION IF NOT EXISTS postgis` (migration `common.0001_postgis`), which needs a role allowed to create the extension, unless it already exists.
- [ ] Dragonfly operator in the cluster: `helm/values/operators/dragonfly.yaml` deploys Dragonfly for the cache and the Celery broker. tc-talos has the operator.
- [ ] Two buckets: media (private, served through presigned URLs) and static (public read; the collect-static hook uploads to it). Add CORS only if a frontend fetches from them.
- [ ] First admin user: run `./manage.py createsuperuser` once in each environment.
- [ ] Helix write-back: `HAWK_HELIX_WRITER` stays `fake` (results are marked sent and never reach Helix) until Helix has the bulk-edit mutation (A3.1.1, `docs/helix-contract.md`). Then a Helix service account with the bulk-edit permission; `HELIX_BASE_DOMAIN` and `HELIX_EMAIL` in the deploy values, `HELIX_PASSWORD` in `extra-secrets` (on AWS an SSM SecureString and an ExternalSecret entry); `HAWK_HELIX_WRITER: pyhelix`.
- [ ] Sentry alert rule for the "entities were ready for more than 24 hours and failed" error of `apps.runs.writeback`.

## tc-talos alpha

- [ ] Deployment entry: chart `hawk-helm` (or `hawk-dev-helm` for a `project/*` build) at a target revision, value files `values/operators/dragonfly.yaml`, `values/traefik.yaml`, `values/alpha.yaml` in that order, and `app.api.ingress.host`.
- [ ] Deploy values with the wiring of `helm/tests/alpha.yaml`: `extraEnvVars` to the database and S3 server Secrets, bucket names.
- [ ] Shared alpha dependencies enabled for hawk: a PostgreSQL database and an S3 server with buckets `media` and `static` (anonymous download on `static`). No mail server. Not Dragonfly: turn off the shared one, because the chart deploys Dragonfly under the same Service name.
- [ ] PostGIS on the shared alpha PostgreSQL: support unknown. Confirm the server has PostGIS installed and that hawk's role can create the extension (or have it created once in hawk's database) before the first alpha deploy.
- [ ] `extra-secrets` with `DJANGO_SECRET_KEY` (and `SENTRY_DSN` if alpha reports errors) in the alpha namespace, named by `extraSecretsName: extra-secrets` in the deploy values, or chart `secrets` and no `extraSecretsName`.

## AWS (EKS + RDS)

Terraform (IDMC Terraform repo, modelled on helix-server's module), per environment:

- [ ] Amazon RDS for PostgreSQL: same major version as `docker-compose.yml`, private subnets, a security group allowing 5432 from the node security group only, encrypted, `manage_master_user_password = true` with automatic rotation off, automated backups, deletion protection, a final snapshot, `prevent_destroy`. The app connects as the master user, which has `rds_superuser`; the `common.0001_postgis` migration runs `CREATE EXTENSION postgis` and needs it.
- [ ] RDS: confirm the engine version and parameter group support PostGIS (`SELECT * FROM pg_available_extensions WHERE name = 'postgis'`).
- [ ] Media bucket (private) and static bucket (public read through a bucket policy on `/*`): `BucketOwnerEnforced`, SSE-S3, a TLS-only `Deny`, CORS only if a frontend fetches from them, `prevent_destroy`.
- [ ] Private bucket for Dragonfly snapshots, with a TLS-only `Deny`.
- [ ] App IAM role trusted by `pods.eks.amazonaws.com` (conditions `aws:SourceAccount` and `aws:SourceArn`), with `s3:ListBucket` on both buckets and object read, write and delete. Pod Identity association for ServiceAccount `hawk` in the app namespace.
- [ ] Dragonfly IAM role with read, write and list on the snapshot bucket; Pod Identity association for ServiceAccount `dragonfly` in the app namespace.
- [ ] SSM parameters under the deployment's path, named after the env vars: `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_DB`, `AWS_S3_MEDIA_BUCKET_NAME`, `AWS_S3_STATIC_BUCKET_NAME`; SecureString `DJANGO_SECRET_KEY` as a write-only value from an ephemeral `random_password`; SecureString `SENTRY_DSN` with a placeholder and `ignore_changes`.
- [ ] The Sentry DSN in the `SENTRY_DSN` parameter before the first sync, or no `SENTRY_DSN` entry in the ExternalSecret: a placeholder DSN stops every pod at startup.
- [ ] Inline policy on the External Secrets Operator role: `ssm:GetParameter`, `ssm:GetParameters`, `ssm:GetParametersByPath` on the path, `secretsmanager:GetSecretValue` and `secretsmanager:DescribeSecret` on the RDS-managed secret, `kms:Decrypt` through SSM and Secrets Manager (`kms:ViaService`).
- [ ] DNS: a Route 53 alias from the host to the cluster's network load balancer, and the host on the load balancer's ACM certificate.

Deploy repo (IDMC ArgoCD repo):

- [ ] ArgoCD Application: chart `hawk-helm` from `ghcr.io/idmc-labs` (OCI, no scheme) at a tag build revision, a pinned `helm.releaseName`, value files `values/operators/dragonfly.yaml`, `values/traefik.yaml`, `values/aws.yaml` in that order, destination namespace = the namespace of the Pod Identity associations. A private chart package needs an ArgoCD OCI repository Secret; a private image needs pull credentials on the nodes.
- [ ] `valuesObject.app`: `api.ingress.host`, `env.AWS_S3_REGION_NAME`, `extraManifests.dragonfly.spec.snapshot.dir` (`s3://` and the snapshot bucket), and `env.APP_ENVIRONMENT: staging` for a staging environment. Map keys and scalars only: a list replaces the chart's whole list.
- [ ] ExternalSecret under `app.extraManifests.extra-secrets` (format in `helm/tests/aws.yaml`), `target.name` equal to `extraSecretsName`: one entry per SSM parameter, plus `POSTGRES_USER` and `POSTGRES_PASSWORD` from the RDS-managed secret.
- [ ] The app namespace in the `conditions` of both ClusterSecretStores (SSM Parameter Store and Secrets Manager).
- [ ] After the first sync: `kubectl get externalsecret extra-secrets` in the app namespace shows `SecretSynced`, and the Application shows Synced. If the ExternalSecret stays OutOfSync, set the fields External Secrets Operator fills in by default (`conversionStrategy`, `decodingStrategy`, `metadataPolicy`, `target.creationPolicy`, `target.deletionPolicy`), or ignore them in the Application.
- [ ] Process: a release that adds a required env var gets its entry (`env`, or SSM and the ExternalSecret) in this repo before it syncs.

Cluster, once (skip what the cluster already has):

- [ ] EKS add-on `eks-pod-identity-agent`.
- [ ] External Secrets Operator serving `external-secrets.io/v1`, its own Pod Identity role, and ClusterSecretStores `aws-parameter-store` and `aws-secrets-manager`.
- [ ] Dragonfly operator with `spec.serviceAccountName`, `spec.pdb` and S3 `spec.snapshot.dir`.
- [ ] Traefik as a NodePort Service behind a Terraform network load balancer: TLS on the load balancer with an ACM certificate, Proxy Protocol v2 to Traefik with the load balancer subnets as trusted IPs, `X-Forwarded-Proto: https` on the TLS entrypoint, IngressClass `traefik`.
- [ ] Stakater Reloader.

App:

- [ ] Presigned media URLs are signed with temporary Pod Identity credentials and can expire after about 15 minutes, before the one-hour `querystring_expire`. Clients fetch a fresh URL instead of keeping one.
