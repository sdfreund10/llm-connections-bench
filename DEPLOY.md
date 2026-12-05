# Deploying llm-connections

One-time GCP + Cloudflare + GitHub setup for the public site and nightly benchmark job. Most GCP steps can be done in the **Google Cloud Console**; `gcloud` equivalents are included where helpful.

Local development does **not** use GCS. Leave `DATA_BUCKET` unset and use `data/` on disk.

## Architecture

| Piece | Name / notes |
|-------|----------------|
| Data bucket | `connections-bench-data-prod` (private GCS) — `games.json`, `connections.json`, `models.json` (pull-only) |
| Public site | Cloudflare Pages project (e.g. `connections-bench`) — Astro `dist/` via [`scripts/publish_site.sh`](scripts/publish_site.sh) |
| Nightly worker | Cloud Run **Job** running [`scripts/nightly_cloud.sh`](scripts/nightly_cloud.sh) |
| Site (code) deploys | GitHub Action [`.github/workflows/deploy-site.yml`](.github/workflows/deploy-site.yml) |
| Image builds | GitHub Action [`.github/workflows/build-image.yml`](.github/workflows/build-image.yml) → Artifact Registry |
| Secrets | `OPENROUTER_API_KEY` and `SENTRY_DSN` in Secret Manager (Job SA only); Cloudflare token/account for site publish |

```text
Cloud Scheduler
    → Cloud Run Job (pull data → nightly CLI → push data → astro build → wrangler pages deploy)
GitHub Actions (site/**)
    → pull data → astro build → wrangler pages deploy
GitHub Actions (image)
    → docker build/push → Artifact Registry → (manual) update Job image
Public users
    → DNS → Cloudflare Pages
```

---

## 1. Data bucket (Console)

Create one **private** GCS bucket (no public `allUsers` access):

| Bucket | Purpose |
|--------|---------|
| `connections-bench-data-prod` | Durable JSON the Job and CI sync |

Site assets go to Cloudflare Pages (§9), not GCS.

### Seed the data bucket (first time)

From a laptop with local `data/` and `gcloud` logged into the project:

```bash
export DATA_BUCKET=connections-bench-data-prod
./scripts/sync_data.sh push
```

[`scripts/sync_data.sh`](scripts/sync_data.sh) copies `games.json` and `connections.json` between local `data/` and the bucket (`pull` / `push`). It also pulls `models.json` best-effort and never pushes it (see below). If `DATA_BUCKET` is unset, both no-op (local mode).

### Active model suite (`models.json`)

Nightly and backfill read the active OpenRouter model list from `gs://$DATA_BUCKET/models.json` when `DATA_BUCKET` is set. Editing that object changes the next run without rebuilding the Job image. The CLI `--model` flag still overrides the file.

**Deploy order:** ship an image that knows about `models.json` first, then seed the object. Older images ignore the file and never push it, so seeding early is safe but has no effect until the new image runs.

**Schema** (see [`scripts/models.example.json`](scripts/models.example.json)):

```json
{
  "models": [
    {"id": "openai/gpt-5.6-sol", "note": "optional hand note"},
    {"id": "anthropic/claude-sonnet-5.5"}
  ]
}
```

`models` must be a non-empty array. Each entry needs a non-empty `id` in `vendor/name` form; `note` is optional. Duplicate ids are invalid.

**Seed / edit:**

```bash
export DATA_BUCKET=connections-bench-data-prod
# First seed from the committed example (matches the in-code MODELS fallback)
gcloud storage cp scripts/models.example.json "gs://${DATA_BUCKET}/models.json"
# Later edits: change a local copy, then
gcloud storage cp models.json "gs://${DATA_BUCKET}/models.json"
```

Or edit the object in the Cloud Console. Sync behavior:

- `sync_data.sh pull` downloads `models.json` best-effort. A missing or failed pull prints a warning, removes any stale local copy, and continues; the Job falls back to the in-code `MODELS` list in [`src/llm_connections/backfill.py`](src/llm_connections/backfill.py).
- `sync_data.sh push` never uploads `models.json`, so a mid-run edit in the bucket is not overwritten.
- Missing, unreadable, or invalid JSON is a soft error (log + Sentry) and the run continues on `MODELS`.

Removing a model from `models.json` stops new nightly runs for that id. Existing rows in `games.json` stay on the site as historical results.

---

## 2. Artifact Registry (Console)

GitHub builds the nightly Job image and pushes it here. **Create the repo before the first image workflow run** — a missing repo often surfaces as a confusing “permission denied” on upload.

1. **Artifact Registry** → **Create repository**
2. Format: **Docker**
3. Name: `llm-connections`
4. Location: `us-central1` (or match `ARTIFACT_REGISTRY_REPO`)

Image path shape:

```text
us-central1-docker.pkg.dev/PROJECT_ID/llm-connections/llm-connections-nightly:main
```

---

## 3. Service accounts (Console)

Create two service accounts under **IAM & Admin → Service accounts**:

### `llm-connections-gha` (GitHub Actions)

Used only by CI. Does **not** need OpenRouter.

Suggested roles (project-level is fine for a small project; tighten to buckets/repos later):

| Role | Why |
|------|-----|
| Storage Object Viewer | Read `games.json` / `connections.json` for site builds |
| Artifact Registry Writer | `docker push` to `llm-connections` |

Cloudflare credentials for site publish live in the GitHub `prod` environment (§6), not on this SA.

### `llm-connections-nightly` (Cloud Run Job)

| Access | Why |
|--------|-----|
| Object Admin on the **data** bucket | Pull/push JSON |
| Secret Manager Secret Accessor on `openrouter-api-key` | LLM calls |
| Secret Manager Secret Accessor on `sentry-dsn` | Sentry error + cron reporting |
| Secret Manager Secret Accessor on Cloudflare secrets | Wrangler Pages deploy from the Job |
| (Invoker setup) | Scheduler must be allowed to run the Job — see below |

---

## 4. Secret Manager (Console)

1. **Secret Manager** → **Create secret** → name `openrouter-api-key` → paste OpenRouter API key
2. **Create secret** → name `sentry-dsn` → paste the DSN from Sentry project **Settings → Client Keys (DSN)** (org `steve-freund`, project `connections-bench`)
3. **Create secret** → name `cloudflare-api-token` → API token with **Account → Cloudflare Pages → Edit**
4. **Create secret** → name `cloudflare-account-id` → Cloudflare account id (Dashboard → Workers & Pages → Account ID)
5. Grant **Secret Manager Secret Accessor** on all Job secrets to `llm-connections-nightly@…`

Do **not** grant OpenRouter / Sentry secrets to the GHA service account. Put Cloudflare credentials for Actions in the GitHub `prod` environment secrets (§6).

Sentry is a no-op when `SENTRY_DSN` is unset (local CLI). On the Job, the SDK reports swallowed per-game failures, soft GCS sync failures, and sends **Cron** check-ins for monitor slug `llm-connections-nightly` (schedule `0 6 * * *` / `America/New_York` — keep in sync with Cloud Scheduler, or override with `SENTRY_MONITOR_SCHEDULE` / `SENTRY_MONITOR_TIMEZONE`).

Python hot-path logs (nightly/backfill/game/sync/update) go to stdout as structured fields (`stage`, `model`, `date`, `status`, suite counts). With `DATA_BUCKET` set the Job emits **JSON** lines (Cloud Logging–friendly); locally the default is compact text. Override with `LOG_FORMAT=json` or `LOG_FORMAT=text`. Shell stage banners in `nightly_cloud.sh` stay human-readable.

---

## 5. Workload Identity Federation for GitHub (Console)

Lets Actions impersonate `llm-connections-gha` with short-lived tokens (no JSON key file).

### 5a. Pool + provider

1. Enable **IAM Service Account Credentials API** (APIs & Services)
2. **IAM & Admin → Workload Identity Federation → Create pool** (e.g. pool id `github`)
3. Add a provider:
   - Type: **OpenID Connect (OIDC)**
   - Issuer: `https://token.actions.githubusercontent.com`
   - Attribute mapping (typical):

     ```text
     google.subject=assertion.sub
     attribute.actor=assertion.actor
     attribute.repository=assertion.repository
     attribute.repository_owner=assertion.repository_owner
     attribute.ref=assertion.ref
     ```

   - Attribute condition (lock to this repo):

     ```text
     assertion.repository == "sdfreund10/llm-connections-bench"
     ```

### 5b. Grant access (impersonation)

On the pool’s **Grant access** screen:

- Access method: **Service account impersonation**
- Service account: `llm-connections-gha@…`
- Principals: attribute **`repository`** = `sdfreund10/llm-connections-bench`

That allows only workflows from this GitHub repo to act as the GHA SA.

### 5c. Copy the provider resource name

For GitHub, you need the **provider** name, **not** a `principal://…` string:

```text
projects/PROJECT_NUMBER/locations/global/workloadIdentityPools/POOL_ID/providers/PROVIDER_ID
```

Console: open the provider → copy **Provider name**.  
`PROJECT_NUMBER` is numeric (e.g. `770645610227`), not the project id string.

---

## 6. GitHub Environment `prod`

Repo → **Settings → Environments → `prod`**.

Add **Variables** (not Secrets) — these are not sensitive; security is the WIF/IAM binding:

| Variable | Example | What it is |
|----------|---------|------------|
| `GCP_PROJECT_ID` | `llm-connections-benchmark` | Project id string |
| `GCP_WORKLOAD_IDENTITY_PROVIDER` | `projects/…/providers/…` | Full provider resource name from §5c |
| `GCP_SERVICE_ACCOUNT` | `llm-connections-gha@….iam.gserviceaccount.com` | SA email |
| `ARTIFACT_REGISTRY_REPO` | `us-central1-docker.pkg.dev/PROJECT_ID/llm-connections` | Registry + repo (no image name) |
| `DATA_BUCKET` | `connections-bench-data-prod` | Optional (workflow has default) |
| `CF_PAGES_PROJECT` | `connections-bench` | Pages project name from Workers & Pages (optional; workflow has default) |
| `CLOUDFLARE_ACCOUNT_ID` | (Account ID from Workers & Pages overview) | Cloudflare account id |

Add **Secrets** on the same `prod` environment:

| Secret | What it is |
|--------|------------|
| `CLOUDFLARE_API_TOKEN` | Token with Pages Edit on the account |

Workflows reference `vars.*` / `secrets.*` and set `environment: prod`. If you put GCP WIF values under **Actions secrets** instead of variables, auth will fail with an empty provider (see Troubleshooting).

### Workflows

| Workflow | When it runs | What it does |
|----------|--------------|--------------|
| `test.yml` | PRs + every push to `main` | `uv run pytest` |
| `deploy-site.yml` | `site/**` on `main`, or manual | Auth → pull JSON → `astro build` → Wrangler Pages deploy |
| `build-image.yml` | Dockerfile/src/scripts/lockfiles on `main`, or manual | Test → build/push `:main` and `:<sha>` |

**Path filters:** editing only `.github/workflows/*.yml` does **not** run deploy-site or build-image. Use **Actions → Run workflow**, or touch a watched path.

After a new image is pushed, point the Job at it (Console: Cloud Run → Job → Edit → Container image, or):

```bash
# Updates which container image the Job runs on the next execution.
# Does not run the Job by itself.
gcloud run jobs update llm-connections-nightly \
  --region=us-central1 \
  --image="us-central1-docker.pkg.dev/PROJECT_ID/llm-connections/llm-connections-nightly:SHA"
```

---

## 7. Cloud Run Job (Console)

Entrypoint in the image: [`scripts/nightly_cloud.sh`](scripts/nightly_cloud.sh)

1. Pull JSON from `$DATA_BUCKET` into local `data/`
2. `uv run llm-connections nightly` (optional container args become `"$@"` — e.g. `--date 2026-09-08`)
3. Push JSON back to the data bucket
4. `npm ci` + `astro build` in `site/`
5. [`scripts/publish_site.sh`](scripts/publish_site.sh) → Cloudflare Pages (`npx wrangler@4 pages deploy`)

**Create Job** (Cloud Run → Jobs):

- Image: `…/llm-connections-nightly:main` (after first successful build-image)
- Service account: `llm-connections-nightly`
- Env: `DATA_BUCKET`, `CF_PAGES_PROJECT` (optional `NIGHTLY_TZ`, e.g. `America/New_York`; optional `SENTRY_ENVIRONMENT=production`, `SENTRY_RELEASE=<image tag>`)
- Secret env: `OPENROUTER_API_KEY` ← `openrouter-api-key`; `SENTRY_DSN` ← `sentry-dsn`; `CLOUDFLARE_API_TOKEN` ← `cloudflare-api-token`; `CLOUDFLARE_ACCOUNT_ID` ← `cloudflare-account-id`
- Timeout: long enough for the full model suite (up to 24h)
- Memory/CPU: start around **4 GiB** / 2 vCPU (Astro build + Wrangler publish peak higher than the suite alone; 2 GiB OOMs on publish)

### Optional CLI create (annotated)

```bash
export PROJECT_ID=YOUR_PROJECT
export REGION=us-central1
export IMAGE="${REGION}-docker.pkg.dev/${PROJECT_ID}/llm-connections/llm-connections-nightly:main"

# Creates an identity the Job runtime will use for GCS + Secret Manager.
gcloud iam service-accounts create llm-connections-nightly \
  --display-name="llm-connections nightly job"

# Allows that SA to read/write objects in the data bucket.
gsutil iam ch \
  "serviceAccount:llm-connections-nightly@${PROJECT_ID}.iam.gserviceaccount.com:roles/storage.objectAdmin" \
  gs://connections-bench-data-prod

# Stores the OpenRouter key as a managed secret (not in the image or env file in git).
echo -n "YOUR_KEY" | gcloud secrets create openrouter-api-key --data-file=-

# Stores the Sentry DSN (Client Keys in the Sentry project UI).
echo -n "YOUR_SENTRY_DSN" | gcloud secrets create sentry-dsn --data-file=-

# Cloudflare Pages credentials for Wrangler (same values as GitHub prod secrets).
echo -n "YOUR_CF_TOKEN" | gcloud secrets create cloudflare-api-token --data-file=-
echo -n "YOUR_CF_ACCOUNT_ID" | gcloud secrets create cloudflare-account-id --data-file=-

# Lets the Job SA read those secrets at runtime.
for secret in openrouter-api-key sentry-dsn cloudflare-api-token cloudflare-account-id; do
  gcloud secrets add-iam-policy-binding "$secret" \
    --member="serviceAccount:llm-connections-nightly@${PROJECT_ID}.iam.gserviceaccount.com" \
    --role="roles/secretmanager.secretAccessor"
done

# Registers the Job definition (image, SA, env, secrets, resources). Does not schedule it.
gcloud run jobs create llm-connections-nightly \
  --image="$IMAGE" \
  --region="$REGION" \
  --service-account="llm-connections-nightly@${PROJECT_ID}.iam.gserviceaccount.com" \
  --set-env-vars="DATA_BUCKET=connections-bench-data-prod,CF_PAGES_PROJECT=connections-bench,NIGHTLY_TZ=America/New_York,SENTRY_ENVIRONMENT=production" \
  --set-secrets="OPENROUTER_API_KEY=openrouter-api-key:latest,SENTRY_DSN=sentry-dsn:latest,CLOUDFLARE_API_TOKEN=cloudflare-api-token:latest,CLOUDFLARE_ACCOUNT_ID=cloudflare-account-id:latest" \
  --task-timeout=24h \
  --max-retries=0 \
  --memory=4Gi \
  --cpu=2
```

To add Sentry / Cloudflare publish to an **existing** Job:

```bash
# One-time secrets (skip any already created):
echo -n "YOUR_SENTRY_DSN" | gcloud secrets create sentry-dsn --data-file=-
echo -n "YOUR_CF_TOKEN" | gcloud secrets create cloudflare-api-token --data-file=-
echo -n "YOUR_CF_ACCOUNT_ID" | gcloud secrets create cloudflare-account-id --data-file=-
for secret in sentry-dsn cloudflare-api-token cloudflare-account-id; do
  gcloud secrets add-iam-policy-binding "$secret" \
    --member="serviceAccount:llm-connections-nightly@${PROJECT_ID}.iam.gserviceaccount.com" \
    --role="roles/secretmanager.secretAccessor"
done

gcloud run jobs update llm-connections-nightly \
  --region="$REGION" \
  --remove-env-vars=SITE_BUCKET \
  --update-env-vars="CF_PAGES_PROJECT=connections-bench,SENTRY_ENVIRONMENT=production" \
  --update-secrets="SENTRY_DSN=sentry-dsn:latest,CLOUDFLARE_API_TOKEN=cloudflare-api-token:latest,CLOUDFLARE_ACCOUNT_ID=cloudflare-account-id:latest"
```

---

## 8. Cloud Scheduler (Console)

1. **Cloud Scheduler** → Create job
2. Frequency: e.g. `0 6 * * *` with time zone `America/New_York`
3. Target: **HTTP** POST to the Cloud Run Jobs “run” API for `llm-connections-nightly`, **or** use the Console’s Cloud Run Job trigger helper if shown
4. Auth: OIDC / OAuth as a SA that has **Cloud Run Invoker** on the Job
5. Keep concurrency at **1** so two nightlies never pull–modify–push `games.json` at once

### Optional CLI create (annotated)

```bash
# Fires an authenticated HTTP request once a day that starts a Job execution.
# The OAuth SA must be allowed to invoke the Job (roles/run.invoker).
gcloud scheduler jobs create http llm-connections-nightly-daily \
  --location="$REGION" \
  --schedule="0 6 * * *" \
  --time-zone="America/New_York" \
  --uri="https://${REGION}-run.googleapis.com/apis/run.googleapis.com/v1/namespaces/${PROJECT_ID}/jobs/llm-connections-nightly:run" \
  --http-method=POST \
  --oauth-service-account-email="llm-connections-nightly@${PROJECT_ID}.iam.gserviceaccount.com"
```

Prefer a dedicated invoker SA with only `roles/run.invoker` if you want least privilege.

---

## 9. Cloudflare Pages + DNS

Public traffic is served by Cloudflare Pages. Custom hostname matches [`site/src/lib/site.ts`](site/src/lib/site.ts): `connections-bench.sfreund.tools`.

### Create the Pages project

1. Cloudflare Dashboard → **Workers & Pages** → **Create** → **Pages** → create an empty project (direct upload), e.g. name `connections-bench`
2. Create an API token: **My Profile → API Tokens → Create Token** with **Account → Cloudflare Pages → Edit** (scoped to this account)
3. Note the **Account ID** from the Workers & Pages overview

Wire those into GitHub `prod` secrets and Secret Manager (§4 / §6). Set `CF_PAGES_PROJECT` to the project name.

### Custom domain

1. Pages project → **Custom domains** → add `connections-bench.sfreund.tools`
2. At your DNS host, **replace** the old LB `A`/`AAAA` records with the CNAME (or other records) Cloudflare shows — they cannot coexist on the same name
3. Wait for HTTPS on Pages to become active (keep the GCP LB/bucket online until this succeeds, in case you need to roll DNS back)

### Manual site upload (smoke test)

```bash
cd site && npm ci && DATA_DIR=../data npm run build
export CF_PAGES_PROJECT=connections-bench
export CLOUDFLARE_API_TOKEN=…
export CLOUDFLARE_ACCOUNT_ID=…
../scripts/publish_site.sh dist
```

### Tear down the old GCS site host (after cutover)

Once Pages HTTPS works on the custom domain, delete or disable the previous GCP site path to stop billing: assets bucket `connections-bench-assets-prod`, HTTPS load balancer / backend bucket, and Cloud CDN. Data bucket stays. DNS should already point at Pages from the custom-domain step above.

---

## Local CLI reminders

```bash
# Refresh puzzles + run model suite for yesterday (or --date / --model)
uv run llm-connections nightly

# Hydrate or publish JSON when DATA_BUCKET is set
./scripts/sync_data.sh pull
./scripts/sync_data.sh push

# Publish a local Astro build to Pages (needs CF_* env)
./scripts/publish_site.sh site/dist
```

Astro reads `DATA_DIR` or `<cwd>/../data` at build time ([`site/src/lib/data.ts`](site/src/lib/data.ts)).

---

## Troubleshooting

### GitHub: `must specify exactly one of "workload_identity_provider" or "credentials_json"`

The auth input was **empty**. Workflows use `vars.GCP_WORKLOAD_IDENTITY_PROVIDER` on environment **`prod`**.

- Put GCP WIF values in **Environment variables** on `prod`, not Actions **Secrets**
- Names must match exactly
- Provider value must be `projects/NUMBER/.../providers/ID`, not `principal://…`

### GitHub: `artifactregistry.repositories.uploadArtifacts` denied (or may not exist)

Usually one of:

1. **Docker repo not created** in Artifact Registry (`llm-connections` in `us-central1`) — create it first
2. GHA SA missing **Artifact Registry Writer**
3. `ARTIFACT_REGISTRY_REPO` / `GCP_SERVICE_ACCOUNT` vars wrong

### Site: Wrangler deploy fails auth / project not found

- Confirm `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID` on the Job / GitHub `prod` environment
- Confirm `CF_PAGES_PROJECT` matches the Pages project name exactly
- Token needs **Cloudflare Pages → Edit** on that account

### Site: custom domain pending or wrong content

- Finish the Pages custom-domain setup and DNS CNAME
- Confirm a successful deploy appears under the project’s **Deployments**

### `deploy-site` / `build-image` didn’t run after a push

Path filters. Only changing workflow YAML (or unrelated paths) skips them. Use **workflow_dispatch** or push under `site/**` / `src/**` / etc.

### Nightly Job: data looks stale or site didn’t update

Check Job logs for which step failed (pull, nightly, push, npm build, publish). A crash after models run but before push leaves GCS on the previous snapshot; the next successful run continues from that.

### Nightly Job: OOM / exit 137 during Wrangler publish

Astro + Wrangler need more headroom than the model suite alone. Bump the Job to at least **4 GiB**, rebuild the image so Wrangler is baked in (avoids a runtime `npx` download), and re-run:

```bash
gcloud run jobs update llm-connections-nightly \
  --region=us-central1 \
  --memory=4Gi
```

---

## Watch: `games.json` size

If nightly logging, skip checks, or `astro build` get slow, consider archiving old dates into historical files. See [`FUTURE.md`](FUTURE.md).
