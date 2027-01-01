#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_FILE="${CLOUD_CONFIG_PATH:-$SCRIPT_DIR/cloud.config}"

# Load local untracked cloud.config without overwriting existing env vars
if [[ -f "$CONFIG_FILE" ]]; then
  while IFS= read -r raw_line || [[ -n "$raw_line" ]]; do
    line="${raw_line%$'\r'}"
    # Trim leading/trailing whitespace
    line="${line#"${line%%[![:space:]]*}"}"
    line="${line%"${line##*[![:space:]]}"}"
    [[ -z "$line" || "$line" == \#* || "$line" != *=* ]] && continue

    key="${line%%=*}"
    val="${line#*=}"
    key="${key%"${key##*[![:space:]]}"}"
    val="${val#"${val%%[![:space:]]*}"}"

    if [[ ${#val} -ge 2 ]]; then
      if [[ "${val:0:1}" == '"' && "${val: -1}" == '"' ]] || [[ "${val:0:1}" == "'" && "${val: -1}" == "'" ]]; then
        val="${val:1:${#val}-2}"
      fi
    fi

    if [[ "$key" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] && [[ -z "${!key:-}" ]]; then
      printf -v "$key" '%s' "$val"
    fi
  done < "$CONFIG_FILE"
fi

# Configuration
PROJECT_ID="${GCP_PROJECT:-$(gcloud config get-value project 2>/dev/null || echo '')}"
REGION="${GCP_REGION:-us-central1}"
SERVICE_NAME="${CLOUD_RUN_SERVICE_NAME:-contentfirewall}"
ALERTS_SERVICE_NAME="${ALERTS_SERVICE_NAME:-contentfirewall-alerts}"
ALERTS_SERVICE_URL="${ALERTS_SERVICE_URL:-}"
CLOUD_TASKS_QUEUE="${CLOUD_TASKS_QUEUE:-contentfirewall-alerts-queue}"
CLIENT_ID="${GOOGLE_CLIENT_ID:-}"
ALLOWED_USERS="${ALLOWED_USERS:-}"
FIRESTORE_DATABASE="${FIRESTORE_DATABASE:-}"
OPENAI_SECRET_NAME="${OPENAI_SECRET_NAME:-}"
PROVIDER="${PROVIDER:-openai}"
MEMORY="${CLOUD_RUN_MEMORY:-512Mi}"
CPU="${CLOUD_RUN_CPU:-1}"
MIN_INSTANCES="${CLOUD_RUN_MIN_INSTANCES:-0}"
MAX_INSTANCES="${CLOUD_RUN_MAX_INSTANCES:-5}"

if [[ -z "$PROJECT_ID" ]]; then
  echo "Error: GCP_PROJECT is not set and no active gcloud project found."
  echo "Set GCP_PROJECT in cloud.config, pass GCP_PROJECT=my-project-id, or run 'gcloud config set project <PROJECT_ID>'."
  exit 1
fi

missing=()
[[ -z "$CLIENT_ID" ]] && missing+=("GOOGLE_CLIENT_ID")
[[ -z "$ALLOWED_USERS" ]] && missing+=("ALLOWED_USERS")
[[ -z "$FIRESTORE_DATABASE" ]] && missing+=("FIRESTORE_DATABASE")
[[ -z "$OPENAI_SECRET_NAME" ]] && missing+=("OPENAI_SECRET_NAME")

if (( ${#missing[@]} > 0 )); then
  echo "Error: Missing required cloud config values: ${missing[*]}"
  echo "Copy cloud.config.example to cloud.config and populate them (or set them as environment variables)."
  exit 1
fi

echo "==> Deploying $SERVICE_NAME to Google Cloud Run (Project: $PROJECT_ID, Region: $REGION)..."

# 1. Enable Required Services
echo "==> Enabling Cloud APIs..."
gcloud services enable \
  run.googleapis.com \
  firestore.googleapis.com \
  secretmanager.googleapis.com \
  artifactregistry.googleapis.com \
  --project="$PROJECT_ID"

# 2. Check or Create OpenAI API key secret in Secret Manager if needed
if ! gcloud secrets describe "$OPENAI_SECRET_NAME" --project="$PROJECT_ID" &>/dev/null; then
  echo "==> Secret $OPENAI_SECRET_NAME not found in Secret Manager."
  read -s -p "Enter your OPENAI_API_KEY: " API_KEY_INPUT
  echo
  printf "%s" "$API_KEY_INPUT" | gcloud secrets create "$OPENAI_SECRET_NAME" --data-file=- --project="$PROJECT_ID"
  echo "==> Secret $OPENAI_SECRET_NAME created."
fi

# 3. Deploy to Cloud Run
echo "==> Building and deploying Cloud Run service..."
if [[ -z "$ALERTS_SERVICE_URL" ]]; then
  ALERTS_SERVICE_URL="$(gcloud run services describe "$ALERTS_SERVICE_NAME" --project="$PROJECT_ID" --region="$REGION" --format='value(status.url)' 2>/dev/null || echo '')"
fi
PROJECT_NUM="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"
SA_EMAIL="${PROJECT_NUM}-compute@developer.gserviceaccount.com"
ENV_FILE="$(mktemp)"
trap 'rm -f "$ENV_FILE"' EXIT
cat > "$ENV_FILE" <<EOF
APP_MODULE: 'contentfirewall.web:app'
PROVIDER: '${PROVIDER}'
GCP_PROJECT: '${PROJECT_ID}'
FIRESTORE_DATABASE: '${FIRESTORE_DATABASE}'
ALLOWED_USERS: '${ALLOWED_USERS}'
GOOGLE_CLIENT_ID: '${CLIENT_ID}'
EOF
if [[ -n "$ALERTS_SERVICE_URL" ]]; then
  cat >> "$ENV_FILE" <<EOF
ALERTS_SERVICE_URL: '${ALERTS_SERVICE_URL}'
CLOUD_TASKS_QUEUE: '${CLOUD_TASKS_QUEUE}'
CLOUD_TASKS_LOCATION: '${REGION}'
CLOUD_TASKS_SERVICE_ACCOUNT: '${SA_EMAIL}'
EOF
fi
gcloud run deploy "$SERVICE_NAME" \
  --source . \
  --project="$PROJECT_ID" \
  --region="$REGION" \
  --platform managed \
  --allow-unauthenticated \
  --set-secrets="OPENAI_API_KEY=${OPENAI_SECRET_NAME}:latest" \
  --env-vars-file="$ENV_FILE" \
  --memory="$MEMORY" \
  --cpu="$CPU" \
  --min-instances="$MIN_INSTANCES" \
  --max-instances="$MAX_INSTANCES"

URL=$(gcloud run services describe "$SERVICE_NAME" --project="$PROJECT_ID" --region="$REGION" --format='value(status.url)')
echo "==> Successfully deployed!"
echo "==> Service URL: $URL"
echo "==> Update CLOUD_RUN_BASE_URL in cloud.config to: $URL"
