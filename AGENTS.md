# AGENTS.md — personal-generic-server

Shared state API + Discord interactions endpoint for all personal projects. One FastAPI service on Cloud Run, backed by Firestore. See `README.md` for the endpoint contract; this file covers deployment/ops details an agent needs to act autonomously.

## Live deployment (already provisioned — do not recreate)

| Thing | Value |
|---|---|
| GCP project | `trans-anchor-401618` |
| Region | `europe-west1` (GCP region — not `eu-west1`, that's AWS naming and doesn't exist in GCP) |
| Cloud Run service | `personal-generic-server` |
| Live URL | `https://personal-generic-server-13749068528.europe-west1.run.app` |
| Firestore | Native mode, `(default)` database, `europe-west1` |
| Firestore collection | `state` (see `main.py`, `STATE_COLLECTION`) |
| Monthly billing budget | $30 cap with alerts (`trans-anchor-401618 monthly cap`) — alert-only, not a hard stop |

### Service accounts (dedicated, least-privilege — do not reuse the default compute SA)

| Service account | Purpose |
|---|---|
| `personal-generic-server-run@trans-anchor-401618.iam.gserviceaccount.com` | Cloud Run **runtime** identity (`--service-account` at deploy time) — needs Firestore access (`roles/datastore.user`) |
| `cloud-build-runner@trans-anchor-401618.iam.gserviceaccount.com` | Generic Cloud **Build** worker for `gcloud run deploy --source .` (builds the container image). Intentionally generic — reusable for other source-based Cloud Run deploys in this project, not personal-generic-server-specific |

### Secrets (Secret Manager, 1:1 mapped to env vars — no combined JSON blob, by explicit decision)

| Secret Manager name | Env var | Notes |
|---|---|---|
| `personal-generic-server-api-key` | `API_KEY` | Bearer token for all `/state/*` routes. Create with `printf '%s'` (NOT `echo`/`print()` with a trailing newline — a trailing `\n` in the secret will never match a Bearer header sent without one; bit us once already) |
| `personal-generic-server-discord-public-key` | `DISCORD_PUBLIC_KEY` | Hex-encoded Ed25519 public key from Discord Developer Portal → your app → General Information → Public Key |
| `personal-generic-server-github-dispatch-token` | `GITHUB_DISPATCH_TOKEN` | GitHub fine-grained PAT, scoped to **only** `ma5638/automations-collections`, with **Actions: Read and write** repo permission — nothing else. Used by `/more-news` to call `POST /repos/ma5638/automations-collections/actions/workflows/claude-briefing.yml/dispatches`. Create at github.com/settings/personal-access-tokens/new; deliberately separate from any PAT used for `git push`/`gh`, so it can be revoked without affecting anything else |

**Secrets resolve to env vars once, at revision creation — not dynamically.** Adding a new secret version does nothing to already-running revisions. After rotating a secret, you must force a new revision:

```bash
gcloud run services update personal-generic-server \
  --region=europe-west1 \
  --update-secrets=API_KEY=personal-generic-server-api-key:latest,DISCORD_PUBLIC_KEY=personal-generic-server-discord-public-key:latest
```

## Bootstrap from scratch (only if this Cloud Run service doesn't exist yet)

Everything below is already live in `trans-anchor-401618` — skip to "Redeploying after a code change" for the normal case. This is the exact sequence to reproduce it in a fresh project/region, in order:

```bash
PROJECT=trans-anchor-401618
REGION=europe-west1

# 1. Enable required APIs
gcloud services enable \
  run.googleapis.com \
  firestore.googleapis.com \
  secretmanager.googleapis.com \
  cloudbuild.googleapis.com \
  artifactregistry.googleapis.com \
  iam.googleapis.com \
  iamcredentials.googleapis.com \
  --project=$PROJECT

# 2. Create Firestore (Native mode). Location is IMMUTABLE once set —
#    changing it later means delete+recreate, plus a ~5min cooldown
#    before the (default) database ID can be reused.
gcloud firestore databases create --location=$REGION --project=$PROJECT

# 3. Dedicated service accounts (do not use the default compute SA)
gcloud iam service-accounts create personal-generic-server-run \
  --display-name="personal-generic-server Cloud Run runtime" --project=$PROJECT

gcloud iam service-accounts create cloud-build-runner \
  --display-name="Generic Cloud Build worker (source-based Cloud Run deploys)" --project=$PROJECT

# 4. Runtime SA: needs Firestore access
gcloud projects add-iam-policy-binding $PROJECT \
  --member="serviceAccount:personal-generic-server-run@${PROJECT}.iam.gserviceaccount.com" \
  --role="roles/datastore.user"

# 5. Build SA: needs to build the image, push it, and write logs
gcloud projects add-iam-policy-binding $PROJECT \
  --member="serviceAccount:cloud-build-runner@${PROJECT}.iam.gserviceaccount.com" \
  --role="roles/cloudbuild.builds.builder"
gcloud projects add-iam-policy-binding $PROJECT \
  --member="serviceAccount:cloud-build-runner@${PROJECT}.iam.gserviceaccount.com" \
  --role="roles/artifactregistry.writer"
gcloud projects add-iam-policy-binding $PROJECT \
  --member="serviceAccount:cloud-build-runner@${PROJECT}.iam.gserviceaccount.com" \
  --role="roles/logging.logWriter"
gcloud projects add-iam-policy-binding $PROJECT \
  --member="serviceAccount:cloud-build-runner@${PROJECT}.iam.gserviceaccount.com" \
  --role="roles/storage.objectViewer"

# 6. Secrets — 1:1 mapped, created with printf so there's NO trailing
#    newline baked in (echo/print() add one and it will never match a
#    Bearer header sent without one)
printf '%s' "$(openssl rand -hex 32)" | gcloud secrets create personal-generic-server-api-key \
  --data-file=- --project=$PROJECT
printf '%s' "<hex-encoded discord public key from the Discord Developer Portal>" \
  | gcloud secrets create personal-generic-server-discord-public-key --data-file=- --project=$PROJECT
printf '%s' "<github fine-grained PAT, ma5638/automations-collections only, Actions: Read and write>" \
  | gcloud secrets create personal-generic-server-github-dispatch-token --data-file=- --project=$PROJECT

# 7. Let the runtime SA read all three secrets
for secret in personal-generic-server-api-key personal-generic-server-discord-public-key personal-generic-server-github-dispatch-token; do
  gcloud secrets add-iam-policy-binding $secret \
    --member="serviceAccount:personal-generic-server-run@${PROJECT}.iam.gserviceaccount.com" \
    --role="roles/secretmanager.secretAccessor" --project=$PROJECT
done

# 8. Optional: monthly spend alert (alert-only, NOT a hard cap — GCP
#    has no built-in way to auto-stop billing without a separate,
#    riskier Pub/Sub-triggered function to disable billing entirely)
gcloud billing budgets create \
  --billing-account=$(gcloud billing projects describe $PROJECT --format="value(billingAccountName)" | sed 's#.*/##') \
  --display-name="${PROJECT} monthly cap" \
  --budget-amount=30USD

# 9. First deploy (from the personal-generic-server repo root)
gcloud run deploy personal-generic-server \
  --source . \
  --region=$REGION \
  --project=$PROJECT \
  --allow-unauthenticated \
  --service-account=personal-generic-server-run@${PROJECT}.iam.gserviceaccount.com \
  --build-service-account=projects/${PROJECT}/serviceAccounts/cloud-build-runner@${PROJECT}.iam.gserviceaccount.com \
  --set-secrets=API_KEY=personal-generic-server-api-key:latest,DISCORD_PUBLIC_KEY=personal-generic-server-discord-public-key:latest,GITHUB_DISPATCH_TOKEN=personal-generic-server-github-dispatch-token:latest

# 10. In the Discord Developer Portal, set the Interactions Endpoint URL
#     to the deployed URL + /discord/interactions (see "Discord app
#     setup" below) — Discord PINGs it before accepting the URL.
```

## Redeploying after a code change

Service, Firestore, service accounts, and secrets already exist — just rebuild and roll a new revision:

```bash
gcloud run deploy personal-generic-server \
  --source . \
  --region=europe-west1 \
  --allow-unauthenticated \
  --service-account=personal-generic-server-run@trans-anchor-401618.iam.gserviceaccount.com \
  --build-service-account=projects/trans-anchor-401618/serviceAccounts/cloud-build-runner@trans-anchor-401618.iam.gserviceaccount.com \
  --set-secrets=API_KEY=personal-generic-server-api-key:latest,DISCORD_PUBLIC_KEY=personal-generic-server-discord-public-key:latest,GITHUB_DISPATCH_TOKEN=personal-generic-server-github-dispatch-token:latest
```

Notes:
- `--allow-unauthenticated` is required and intentional: Cloud Run IAM auth is all-or-nothing per service, and Discord's Interactions endpoint can't authenticate via Google IAM. Every route enforces its own auth in `main.py`'s single `@app.middleware("http")` (Ed25519 signature on `/discord/interactions`, Bearer API key on everything else) — that's what actually protects it, not network privacy.
- `--build-service-account` needs the **full resource path** (`projects/<id>/serviceAccounts/<email>`), not a bare email — a bare email is rejected.
- A plain `gcloud run deploy --source .` with no flags will silently fall back to Cloud Run defaults (default SA, no secrets) — always pass the full flag set above, or update only what changed via `gcloud run services update`.

## Consuming this service from another repo's GitHub Actions

```bash
curl -s https://personal-generic-server-13749068528.europe-west1.run.app/state/<namespace> \
  -H "Authorization: Bearer ${WEB_API_KEY}"

curl -s -X POST https://personal-generic-server-13749068528.europe-west1.run.app/state/<namespace>/append \
  -H "Authorization: Bearer ${WEB_API_KEY}" \
  -H "Content-Type: application/json" \
  -d '{"items": ["..."], "max_items": 200}'
```

`<namespace>` is a free-form path segment, e.g. `automations-collections/claude-briefing-seen-links` — one Firestore document per namespace, created on first write, no schema setup needed. The consuming repo needs a GitHub Actions secret holding the same value as `personal-generic-server-api-key` (convention used so far: `WEB_API_KEY`).

## Discord app setup (one-time, in Discord Developer Portal)

1. Application → General Information → Public Key → store as the `personal-generic-server-discord-public-key` secret (see above).
2. Application → General Information → **Interactions Endpoint URL** → `https://personal-generic-server-13749068528.europe-west1.run.app/discord/interactions`. Discord sends a `type: 1` PING to this URL and requires a valid `{"type": 1}` response signed-and-verified before it accepts the URL — make sure the currently-serving revision actually has the real Discord public key (see the "resolve once, at revision creation" note above; this exact issue caused a verification failure before).
3. Slash commands are **not** auto-discovered from code. Each command must be registered via `PUT https://discord.com/api/v10/applications/{application_id}/commands` using the app's **Bot Token** (Bot tab in the portal — a separate credential from the Public Key, not yet obtained as of this writing) before it will appear in Discord's UI.
4. The Interactions webhook only supports request/response interactions (slash commands, buttons, etc). Passive events like `MESSAGE_REACTION_ADD` require a persistent Gateway WebSocket connection and are architecturally out of scope for this HTTP-only service.

## Local dev / testing without live GCP

`main.py` has no test suite checked in yet. If adding one, the pattern used during initial development was stubbing `fastapi`, `google.cloud.firestore`, `pydantic`, and `nacl.*` into `sys.modules` to unit-test the real route logic without installing dependencies — and using the real, already-installed `cryptography` package to generate/verify actual Ed25519 signatures as a stand-in for PyNaCl in signature-verification tests.
