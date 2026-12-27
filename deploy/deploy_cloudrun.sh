#!/usr/bin/env bash
# Deploy rota-clip-worker (Rota universal video plugin: REST/OpenAPI + MCP) to Google Cloud Run.
# Free tier only: min-instances 0, max-instances 2, no Cloud SQL / VPC connector / NAT.
#
# Optional egress:
#   Tailscale exit node: printf '%s' "$TAILSCALE_AUTHKEY" | gcloud secrets create tailscale-authkey --data-file=-
#   BYO proxy:           printf '%s' "$BYO_PROXY_URL" | gcloud secrets create rota-byo-proxy-url --data-file=-
#   Drive: share the destination folder (default "Rota_Clips") with the runtime service account as Editor.
set -euo pipefail

PROJECT="${PROJECT:-voltgridnews}"
REGION="${REGION:-us-central1}"
SERVICE="${SERVICE:-rota-clip-worker}"
EXIT_NODE="${TAILSCALE_EXIT_NODE:-}"
REQUIRE_PROXY="${REQUIRE_PROXY:-0}"
PROXY_MODE="${PROXY_MODE:-auto}"
DRIVE_FOLDER="${DEFAULT_DRIVE_FOLDER:-Rota_Clips}"
RUNTIME_SA="${RUNTIME_SA:-301261432106-compute@developer.gserviceaccount.com}"
GCLOUD="${GCLOUD:-/workspace/voltgrid-dual-gpu/google-cloud-sdk/bin/gcloud}"
cd "$(dirname "$0")/.."

ENV_VARS="GOOGLE_CLOUD_PROJECT=${PROJECT},JOB_STORE=auto,REQUIRE_PROXY=${REQUIRE_PROXY}"
ENV_VARS="${ENV_VARS},TAILSCALE_HOSTNAME=rota-clip-worker,DEFAULT_DRIVE_FOLDER=${DRIVE_FOLDER},PROXY_MODE=${PROXY_MODE}"
[ -n "${EXIT_NODE}" ] && ENV_VARS="${ENV_VARS},TAILSCALE_EXIT_NODE=${EXIT_NODE}"
[ -n "${DRIVE_FOLDER_ID:-}" ] && ENV_VARS="${ENV_VARS},DRIVE_FOLDER_ID=${DRIVE_FOLDER_ID}"
[ -n "${GCS_BUCKET:-}" ] && ENV_VARS="${ENV_VARS},GCS_BUCKET=${GCS_BUCKET}"
[ -n "${PUBLIC_BASE_URL:-}" ] && ENV_VARS="${ENV_VARS},PUBLIC_BASE_URL=${PUBLIC_BASE_URL}"
[ -n "${ALLOW_REQUEST_PROXY_URL:-}" ] && ENV_VARS="${ENV_VARS},ALLOW_REQUEST_PROXY_URL=${ALLOW_REQUEST_PROXY_URL}"

# API_BEARER_TOKEN always comes from Secret Manager (rota-api-token).
SECRETS="API_BEARER_TOKEN=rota-api-token:latest"
if "$GCLOUD" secrets describe tailscale-authkey --project "$PROJECT" >/dev/null 2>&1; then
  SECRETS="${SECRETS},TAILSCALE_AUTHKEY=tailscale-authkey:latest"
  echo "tailscale-authkey found: deploying with Tailscale (exit node: ${EXIT_NODE:-none})"
else
  echo "tailscale-authkey not found: deploying without Tailscale"
fi
if "$GCLOUD" secrets describe rota-byo-proxy-url --project "$PROJECT" >/dev/null 2>&1; then
  SECRETS="${SECRETS},BYO_PROXY_URL=rota-byo-proxy-url:latest"
  echo "rota-byo-proxy-url found: BYO proxy available"
fi

"$GCLOUD" run deploy "$SERVICE" \
  --project "$PROJECT" \
  --region "$REGION" \
  --source . \
  --service-account "$RUNTIME_SA" \
  --min-instances 0 \
  --max-instances 2 \
  --memory 1Gi \
  --cpu 1 \
  --concurrency 1 \
  --timeout 900 \
  --cpu-boost \
  --no-allow-unauthenticated \
  --set-env-vars "$ENV_VARS" \
  --set-secrets "$SECRETS"

echo "Deployed: $(${GCLOUD} run services describe ${SERVICE} --region ${REGION} --project ${PROJECT} --format='value(status.url)')"
