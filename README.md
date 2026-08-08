# personal-generic-server

Shared state API + Discord interactions endpoint, one FastAPI service on Cloud Run.

## Endpoints

| Route | Auth | Purpose |
|---|---|---|
| `GET /state/{namespace}` | API key | Read the current value stored at `namespace` (`null` if never set) |
| `PUT /state/{namespace}` | API key | Overwrite the value at `namespace` — body: `{"value": <any JSON>}` |
| `DELETE /state/{namespace}` | API key | Clear `namespace` |
| `POST /state/{namespace}/append` | API key | Treat the stored value as a list: append new items, dedupe, trim to `max_items`, save — body: `{"items": [...], "max_items": 200}` |
| `POST /discord/interactions` | Discord Ed25519 signature | Discord interactions webhook (slash commands / buttons) |

`namespace` is a free-form string, e.g. `automations-collections/claude-briefing-seen-links` — one Firestore document per namespace, no schema required up front.

Every route requires either a valid `Authorization: Bearer <API_KEY>` header or, for `/discord/interactions` only, a valid Discord request signature — enforced in one middleware in `main.py`, dispatched on path.

## Required secrets

Two separate Secret Manager secrets, mapped 1:1 to env vars (no combined JSON blob):

| Secret Manager secret name | Env var | Value |
|---|---|---|
| `personal-generic-server-api-key` | `API_KEY` | Random string. Callers send it as `Authorization: Bearer <value>` |
| `personal-generic-server-discord-public-key` | `DISCORD_PUBLIC_KEY` | Hex-encoded Ed25519 public key from the Discord Developer Portal (Application → General Information → Public Key) |

## Deploy (manual — needs your GCP access)

```bash
# One-time: enable Firestore (Native mode) in the project if not already done
gcloud firestore databases create --location=<region>

# Create the secrets (values only, never commit them)
echo -n "<your-random-api-key>" | gcloud secrets create personal-generic-server-api-key --data-file=-
echo -n "<discord-public-key-hex>" | gcloud secrets create personal-generic-server-discord-public-key --data-file=-

# Build and deploy
gcloud run deploy personal-generic-server \
  --source . \
  --region=<region> \
  --allow-unauthenticated \
  --set-secrets=API_KEY=personal-generic-server-api-key:latest,DISCORD_PUBLIC_KEY=personal-generic-server-discord-public-key:latest
```

`--allow-unauthenticated` is required — Cloud Run's IAM auth is all-or-nothing per service, and Discord can't authenticate via Google IAM, so the whole service has to be network-public. Every route's own auth (API key or Discord signature) is what actually protects it.

After deploying, set the Cloud Run URL + `/discord/interactions` as the **Interactions Endpoint URL** in the Discord Developer Portal — Discord will send a PING to verify it before accepting the URL.

## Calling it from another repo's GitHub Actions workflow

```bash
curl -s https://<cloud-run-url>/state/some-project/some-key \
  -H "Authorization: Bearer ${PERSONAL_GENERIC_SERVER_API_KEY}"

curl -s -X POST https://<cloud-run-url>/state/some-project/some-key/append \
  -H "Authorization: Bearer ${PERSONAL_GENERIC_SERVER_API_KEY}" \
  -H "Content-Type: application/json" \
  -d '{"items": ["https://example.com/a"], "max_items": 200}'
```

`PERSONAL_GENERIC_SERVER_API_KEY` would be stored as a GitHub Actions secret in each consuming repo, holding the same value as the `personal-generic-server-api-key` Secret Manager secret above.
