#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_FILE="${CLOUD_CONFIG_PATH:-$SCRIPT_DIR/cloud.config}"

if [[ -f "$CONFIG_FILE" ]]; then
  while IFS= read -r raw_line || [[ -n "$raw_line" ]]; do
    line="${raw_line%$'\r'}"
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

RAW_PROJECT="${GCP_PROJECT:-$(gcloud config get-value project 2>/dev/null || echo '')}"
if [[ -z "$RAW_PROJECT" ]]; then
  echo "Error: GCP_PROJECT is not set and no active gcloud project found."
  exit 1
fi

PROJECT_ID="$(gcloud projects describe "$RAW_PROJECT" --format='value(projectId)')"
PROJECT_NUM="$(gcloud projects describe "$RAW_PROJECT" --format='value(projectNumber)')"
REGION="${GCP_REGION:-us-central1}"
ALERTS_SERVICE_NAME="${ALERTS_SERVICE_NAME:-contentfirewall-alerts}"
FIRESTORE_DATABASE="${FIRESTORE_DATABASE:-}"
OPENAI_SECRET_NAME="${OPENAI_SECRET_NAME:-}"
FCM_PROJECT_ID="${FCM_PROJECT_ID:-$PROJECT_ID}"
CLOUD_TASKS_QUEUE="${CLOUD_TASKS_QUEUE:-contentfirewall-alerts-queue}"
ALERTS_SCHEDULE="${ALERTS_SCHEDULE:-*/30 * * * *}"
SCHEDULER_JOB_NAME="${ALERTS_SCHEDULER_JOB:-contentfirewall-alerts-poll}"
PROVIDER="${PROVIDER:-openai}"
MEMORY="${CLOUD_RUN_MEMORY:-512Mi}"
CPU="${CLOUD_RUN_CPU:-1}"
ALERTS_MAX_INSTANCES="${ALERTS_MAX_INSTANCES:-3}"
MAX_ARTICLES="${ALERT_MAX_ARTICLES_PER_RUN:-30}"
MAX_NOTIFS="${ALERT_MAX_NOTIFICATIONS_PER_RUN:-5}"
DECISION_MODEL="${ALERT_DECISION_MODEL:-gpt-6-luna}"
PUSH_THRESHOLD="${ALERT_PUSH_THRESHOLD:-0.75}"
INBOX_THRESHOLD="${ALERT_INBOX_THRESHOLD:-0.55}"
EVENT_BUS_BACKEND="${EVENT_BUS_BACKEND:-pubsub}"
RETENTION_DAYS="${RETENTION_DAYS:-30}"
TOPIC_ARTICLES="${PUBSUB_TOPIC_ARTICLES:-contentfirewall-articles}"
TOPIC_MATCHED="${PUBSUB_TOPIC_ALERTS_MATCHED:-contentfirewall-alerts-matched}"
TOPIC_DLQ="${PUBSUB_TOPIC_ALERTS_DLQ:-contentfirewall-alerts-dlq}"

if [[ -z "$FIRESTORE_DATABASE" || -z "$OPENAI_SECRET_NAME" ]]; then
  echo "Error: FIRESTORE_DATABASE and OPENAI_SECRET_NAME must be set in cloud.config."
  exit 1
fi

SA_EMAIL="${PROJECT_NUM}-compute@developer.gserviceaccount.com"
SERVICE_ACCOUNT="serviceAccount:${SA_EMAIL}"
PUBSUB_SA="serviceAccount:service-${PROJECT_NUM}@gcp-sa-pubsub.iam.gserviceaccount.com"
RETENTION_DURATION="${RETENTION_DAYS}d"

ensure_topic() {
  local topic="$1"
  if gcloud pubsub topics describe "$topic" --project="$PROJECT_ID" &>/dev/null; then
    gcloud pubsub topics update "$topic" --project="$PROJECT_ID" --message-retention-duration="$RETENTION_DURATION" >/dev/null
  else
    gcloud pubsub topics create "$topic" --project="$PROJECT_ID" --message-retention-duration="$RETENTION_DURATION"
  fi
}

ensure_push_sub() {
  local sub="$1" topic="$2" endpoint="$3"
  if gcloud pubsub subscriptions describe "$sub" --project="$PROJECT_ID" &>/dev/null; then
    gcloud pubsub subscriptions update "$sub" \
      --project="$PROJECT_ID" \
      --push-endpoint="$endpoint" \
      --push-auth-service-account="$SA_EMAIL" \
      --push-auth-token-audience="$ALERTS_URL" \
      --ack-deadline=180 \
      --min-retry-delay=10s \
      --max-retry-delay=600s \
      --dead-letter-topic="$TOPIC_DLQ" \
      --max-delivery-attempts=5 >/dev/null
  else
    gcloud pubsub subscriptions create "$sub" \
      --project="$PROJECT_ID" \
      --topic="$topic" \
      --push-endpoint="$endpoint" \
      --push-auth-service-account="$SA_EMAIL" \
      --push-auth-token-audience="$ALERTS_URL" \
      --ack-deadline=180 \
      --min-retry-delay=10s \
      --max-retry-delay=600s \
      --dead-letter-topic="$TOPIC_DLQ" \
      --max-delivery-attempts=5
  fi
  gcloud pubsub subscriptions add-iam-policy-binding "$sub" \
    --project="$PROJECT_ID" \
    --member="$PUBSUB_SA" \
    --role="roles/pubsub.subscriber" >/dev/null
}

echo "==> Deploying $ALERTS_SERVICE_NAME & Pub/Sub Event Bus (Project: $PROJECT_ID, Region: $REGION)..."

gcloud services enable \
  run.googleapis.com \
  firestore.googleapis.com \
  secretmanager.googleapis.com \
  cloudbuild.googleapis.com \
  artifactregistry.googleapis.com \
  cloudtasks.googleapis.com \
  cloudscheduler.googleapis.com \
  pubsub.googleapis.com \
  --project="$PROJECT_ID"

gcloud secrets add-iam-policy-binding "$OPENAI_SECRET_NAME" \
  --member="$SERVICE_ACCOUNT" \
  --role="roles/secretmanager.secretAccessor" \
  --project="$PROJECT_ID" >/dev/null

gcloud projects add-iam-policy-binding "$FCM_PROJECT_ID" \
  --member="$SERVICE_ACCOUNT" \
  --role="roles/firebasecloudmessaging.admin" \
  --condition=None >/dev/null

gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="$SERVICE_ACCOUNT" \
  --role="roles/cloudtasks.enqueuer" \
  --condition=None >/dev/null

gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="$SERVICE_ACCOUNT" \
  --role="roles/pubsub.publisher" \
  --condition=None >/dev/null

gcloud iam service-accounts add-iam-policy-binding "$SA_EMAIL" \
  --member="$SERVICE_ACCOUNT" \
  --role="roles/iam.serviceAccountUser" \
  --project="$PROJECT_ID" >/dev/null

gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="$PUBSUB_SA" \
  --role="roles/iam.serviceAccountTokenCreator" \
  --condition=None >/dev/null

if ! gcloud tasks queues describe "$CLOUD_TASKS_QUEUE" --location="$REGION" --project="$PROJECT_ID" &>/dev/null; then
  gcloud tasks queues create "$CLOUD_TASKS_QUEUE" \
    --location="$REGION" \
    --project="$PROJECT_ID" \
    --max-attempts=3 \
    --max-dispatches-per-second=5
fi

ensure_topic "$TOPIC_ARTICLES"
ensure_topic "$TOPIC_MATCHED"
ensure_topic "$TOPIC_DLQ"

gcloud pubsub topics add-iam-policy-binding "$TOPIC_DLQ" \
  --project="$PROJECT_ID" \
  --member="$PUBSUB_SA" \
  --role="roles/pubsub.publisher" >/dev/null

for col in ingested_articles alerts evaluated_articles; do
  gcloud firestore fields ttls update expiresAt \
    --collection-group="$col" \
    --database="$FIRESTORE_DATABASE" \
    --project="$PROJECT_ID" \
    --enable-ttl \
    --async >/dev/null 2>&1 || true
done

ENV_FILE="$(mktemp)"
trap 'rm -f "$ENV_FILE"' EXIT
cat > "$ENV_FILE" <<EOF
APP_MODULE: 'contentfirewall.alerts_service:app'
PROVIDER: '${PROVIDER}'
GCP_PROJECT: '${PROJECT_ID}'
FIRESTORE_DATABASE: '${FIRESTORE_DATABASE}'
FCM_PROJECT_ID: '${FCM_PROJECT_ID}'
ALERT_MAX_ARTICLES_PER_RUN: '${MAX_ARTICLES}'
ALERT_MAX_NOTIFICATIONS_PER_RUN: '${MAX_NOTIFS}'
ALERT_DECISION_MODEL: '${DECISION_MODEL}'
ALERT_PUSH_THRESHOLD: '${PUSH_THRESHOLD}'
ALERT_INBOX_THRESHOLD: '${INBOX_THRESHOLD}'
EVENT_BUS_BACKEND: '${EVENT_BUS_BACKEND}'
RETENTION_DAYS: '${RETENTION_DAYS}'
PUBSUB_TOPIC_ARTICLES: '${TOPIC_ARTICLES}'
PUBSUB_TOPIC_ALERTS_MATCHED: '${TOPIC_MATCHED}'
REQUIRE_OIDC_AUTH: 'true'
ALLOWED_INVOKER_EMAILS: '${SA_EMAIL}'
EOF
gcloud run deploy "$ALERTS_SERVICE_NAME" \
  --source . \
  --project="$PROJECT_ID" \
  --region="$REGION" \
  --platform managed \
  --no-allow-unauthenticated \
  --set-secrets="OPENAI_API_KEY=${OPENAI_SECRET_NAME}:latest" \
  --env-vars-file="$ENV_FILE" \
  --memory="$MEMORY" \
  --cpu="$CPU" \
  --min-instances=0 \
  --max-instances="$ALERTS_MAX_INSTANCES" \
  --timeout=300

ALERTS_URL="$(gcloud run services describe "$ALERTS_SERVICE_NAME" --project="$PROJECT_ID" --region="$REGION" --format='value(status.url)')"

gcloud run services add-iam-policy-binding "$ALERTS_SERVICE_NAME" \
  --region="$REGION" \
  --project="$PROJECT_ID" \
  --member="$SERVICE_ACCOUNT" \
  --role="roles/run.invoker" >/dev/null

ensure_push_sub "contentfirewall-articles-decision-sub" "$TOPIC_ARTICLES" "${ALERTS_URL}/pubsub/articles"
ensure_push_sub "contentfirewall-alerts-fcm-sub" "$TOPIC_MATCHED" "${ALERTS_URL}/pubsub/channels/fcm"
ensure_push_sub "contentfirewall-alerts-webhook-sub" "$TOPIC_MATCHED" "${ALERTS_URL}/pubsub/channels/webhook"

TARGET_URI="${ALERTS_URL}/tasks/relay-feeds"
if gcloud scheduler jobs describe "$SCHEDULER_JOB_NAME" --location="$REGION" --project="$PROJECT_ID" &>/dev/null; then
  gcloud scheduler jobs update http "$SCHEDULER_JOB_NAME" \
    --location="$REGION" \
    --project="$PROJECT_ID" \
    --schedule="$ALERTS_SCHEDULE" \
    --uri="$TARGET_URI" \
    --http-method=POST \
    --update-headers="Content-Type=application/json" \
    --message-body="{}" \
    --oidc-service-account-email="$SA_EMAIL" \
    --oidc-token-audience="$ALERTS_URL" \
    --attempt-deadline=300s
else
  gcloud scheduler jobs create http "$SCHEDULER_JOB_NAME" \
    --location="$REGION" \
    --project="$PROJECT_ID" \
    --schedule="$ALERTS_SCHEDULE" \
    --uri="$TARGET_URI" \
    --http-method=POST \
    --headers="Content-Type=application/json" \
    --message-body="{}" \
    --oidc-service-account-email="$SA_EMAIL" \
    --oidc-token-audience="$ALERTS_URL" \
    --attempt-deadline=300s
fi

echo "==> Alerts service & Pub/Sub Event Bus deployed: $ALERTS_URL"
