# PowerShell deployment script for the dedicated Content Firewall Alerts Cloud Run service,
# Cloud Pub/Sub 30-day event bus + OIDC push subscriptions + DLQ, Firestore 30-day TTLs,
# Cloud Tasks queue, cross-project FCM IAM binding, and Cloud Scheduler relay job.
$ErrorActionPreference = "Stop"

# Load local untracked cloud.config (environment variables take precedence)
$ConfigPath = if ($env:CLOUD_CONFIG_PATH) { $env:CLOUD_CONFIG_PATH } else { Join-Path $PSScriptRoot "cloud.config" }
$Config = @{}
if (Test-Path $ConfigPath) {
    foreach ($rawLine in Get-Content -Path $ConfigPath -Encoding UTF8) {
        $line = $rawLine.Trim()
        if (-not $line -or $line.StartsWith("#") -or -not $line.Contains("=")) {
            continue
        }
        $idx = $line.IndexOf("=")
        $key = $line.Substring(0, $idx).Trim()
        $val = $line.Substring($idx + 1).Trim()
        if ($val.Length -ge 2 -and (($val.StartsWith('"') -and $val.EndsWith('"')) -or ($val.StartsWith("'") -and $val.EndsWith("'")))) {
            $val = $val.Substring(1, $val.Length - 2)
        }
        if ($key) {
            $Config[$key] = $val
        }
    }
}

function Get-ConfigValue {
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [string]$Default = ""
    )
    $envVal = [Environment]::GetEnvironmentVariable($Name)
    if (-not [string]::IsNullOrWhiteSpace($envVal)) {
        return $envVal.Trim()
    }
    if ($Config.ContainsKey($Name) -and -not [string]::IsNullOrWhiteSpace($Config[$Name])) {
        return $Config[$Name].Trim()
    }
    return $Default
}

function Ensure-PubSubTopic {
    param(
        [string]$TopicName,
        [string]$ProjectId,
        [string]$RetentionDuration
    )
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    gcloud pubsub topics describe $TopicName --project=$ProjectId 2>$null | Out-Null
    $exists = ($LASTEXITCODE -eq 0)
    $ErrorActionPreference = $prevPref

    if (-not $exists) {
        gcloud pubsub topics create $TopicName `
            --project=$ProjectId `
            --message-retention-duration=$RetentionDuration
    } else {
        gcloud pubsub topics update $TopicName `
            --project=$ProjectId `
            --message-retention-duration=$RetentionDuration | Out-Null
    }
}

function Ensure-PubSubPushSubscription {
    param(
        [string]$SubName,
        [string]$TopicName,
        [string]$PushEndpoint,
        [string]$ProjectId,
        [string]$SaEmail,
        [string]$Audience,
        [string]$DlqTopic,
        [string]$PubSubServiceAgent
    )
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    gcloud pubsub subscriptions describe $SubName --project=$ProjectId 2>$null | Out-Null
    $exists = ($LASTEXITCODE -eq 0)
    $ErrorActionPreference = $prevPref

    if (-not $exists) {
        gcloud pubsub subscriptions create $SubName `
            --project=$ProjectId `
            --topic=$TopicName `
            --push-endpoint=$PushEndpoint `
            --push-auth-service-account=$SaEmail `
            --push-auth-token-audience=$Audience `
            --ack-deadline=180 `
            --min-retry-delay=10s `
            --max-retry-delay=600s `
            --dead-letter-topic=$DlqTopic `
            --max-delivery-attempts=5
    } else {
        gcloud pubsub subscriptions update $SubName `
            --project=$ProjectId `
            --push-endpoint=$PushEndpoint `
            --push-auth-service-account=$SaEmail `
            --push-auth-token-audience=$Audience `
            --ack-deadline=180 `
            --min-retry-delay=10s `
            --max-retry-delay=600s `
            --dead-letter-topic=$DlqTopic `
            --max-delivery-attempts=5 | Out-Null
    }

    gcloud pubsub subscriptions add-iam-policy-binding $SubName `
        --project=$ProjectId `
        --member=$PubSubServiceAgent `
        --role="roles/pubsub.subscriber" 2>$null | Out-Null
}

$RAW_PROJECT = Get-ConfigValue "GCP_PROJECT"
if (-not $RAW_PROJECT) {
    $RAW_PROJECT = (gcloud config get-value project 2>$null)
    if ($RAW_PROJECT) { $RAW_PROJECT = $RAW_PROJECT.Trim() }
}
if (-not $RAW_PROJECT) {
    Write-Error "GCP project is not set. Set GCP_PROJECT in cloud.config or run 'gcloud config set project <PROJECT_ID>'."
    exit 1
}

$PROJECT_INFO = (gcloud projects describe $RAW_PROJECT --format="json" | ConvertFrom-Json)
$PROJECT_ID = $PROJECT_INFO.projectId
$PROJECT_NUM = $PROJECT_INFO.projectNumber

$REGION = Get-ConfigValue "GCP_REGION" "us-central1"
$ALERTS_SERVICE_NAME = Get-ConfigValue "ALERTS_SERVICE_NAME" "contentfirewall-alerts"
$FIRESTORE_DATABASE = Get-ConfigValue "FIRESTORE_DATABASE"
$OPENAI_SECRET_NAME = Get-ConfigValue "OPENAI_SECRET_NAME"
$FCM_PROJECT_ID = Get-ConfigValue "FCM_PROJECT_ID" $PROJECT_ID
$CLOUD_TASKS_QUEUE = Get-ConfigValue "CLOUD_TASKS_QUEUE" "contentfirewall-alerts-queue"
$ALERTS_SCHEDULE = Get-ConfigValue "ALERTS_SCHEDULE" "*/30 * * * *"
$SCHEDULER_JOB_NAME = Get-ConfigValue "ALERTS_SCHEDULER_JOB" "contentfirewall-alerts-poll"
$PROVIDER = Get-ConfigValue "PROVIDER" "openai"
$MEMORY = Get-ConfigValue "CLOUD_RUN_MEMORY" "512Mi"
$CPU = Get-ConfigValue "CLOUD_RUN_CPU" "1"
$ALERTS_MAX_INSTANCES = Get-ConfigValue "ALERTS_MAX_INSTANCES" "3"
$MAX_ARTICLES = Get-ConfigValue "ALERT_MAX_ARTICLES_PER_RUN" "30"
$MAX_NOTIFS = Get-ConfigValue "ALERT_MAX_NOTIFICATIONS_PER_RUN" "5"
$DECISION_MODEL = Get-ConfigValue "ALERT_DECISION_MODEL" "gpt-6-luna"
$PUSH_THRESHOLD = Get-ConfigValue "ALERT_PUSH_THRESHOLD" "0.75"
$INBOX_THRESHOLD = Get-ConfigValue "ALERT_INBOX_THRESHOLD" "0.55"
$EVENT_BUS_BACKEND = Get-ConfigValue "EVENT_BUS_BACKEND" "pubsub"
$RETENTION_DAYS = Get-ConfigValue "RETENTION_DAYS" "30"
$TOPIC_ARTICLES = Get-ConfigValue "PUBSUB_TOPIC_ARTICLES" "contentfirewall-articles"
$TOPIC_MATCHED = Get-ConfigValue "PUBSUB_TOPIC_ALERTS_MATCHED" "contentfirewall-alerts-matched"
$TOPIC_DLQ = Get-ConfigValue "PUBSUB_TOPIC_ALERTS_DLQ" "contentfirewall-alerts-dlq"

$Missing = @()
if (-not $FIRESTORE_DATABASE) { $Missing += "FIRESTORE_DATABASE" }
if (-not $OPENAI_SECRET_NAME) { $Missing += "OPENAI_SECRET_NAME" }
if ($Missing.Count -gt 0) {
    Write-Error "Missing required cloud config values: $($Missing -join ', ')."
    exit 1
}

$SA_EMAIL = "${PROJECT_NUM}-compute@developer.gserviceaccount.com"
$SERVICE_ACCOUNT = "serviceAccount:$SA_EMAIL"
$PUBSUB_SA = "serviceAccount:service-${PROJECT_NUM}@gcp-sa-pubsub.iam.gserviceaccount.com"
$RETENTION_DURATION = "${RETENTION_DAYS}d"

Write-Host "==> Deploying $ALERTS_SERVICE_NAME & Pub/Sub Event Bus..." -ForegroundColor Cyan
Write-Host "    Project ID:     $PROJECT_ID ($PROJECT_NUM)"
Write-Host "    Region:         $REGION"
Write-Host "    Firestore DB:   $FIRESTORE_DATABASE (TTL: ${RETENTION_DAYS}d)"
Write-Host "    FCM Project:    $FCM_PROJECT_ID"
Write-Host "    Event Bus:      $EVENT_BUS_BACKEND ($TOPIC_ARTICLES, $TOPIC_MATCHED, DLQ: $TOPIC_DLQ)"
Write-Host "    Schedule:       $ALERTS_SCHEDULE"

# 1. Enable Required Google Cloud APIs
Write-Host "`n==> Enabling required Cloud APIs..." -ForegroundColor Cyan
gcloud services enable `
    run.googleapis.com `
    firestore.googleapis.com `
    secretmanager.googleapis.com `
    cloudbuild.googleapis.com `
    artifactregistry.googleapis.com `
    cloudtasks.googleapis.com `
    cloudscheduler.googleapis.com `
    pubsub.googleapis.com `
    --project=$PROJECT_ID

# 2. Grant IAM bindings
Write-Host "`n==> Configuring IAM permissions for $SA_EMAIL and Pub/Sub service agent..." -ForegroundColor Cyan
gcloud secrets add-iam-policy-binding $OPENAI_SECRET_NAME `
    --member=$SERVICE_ACCOUNT `
    --role="roles/secretmanager.secretAccessor" `
    --project=$PROJECT_ID 2>$null | Out-Null

gcloud projects add-iam-policy-binding $FCM_PROJECT_ID `
    --member=$SERVICE_ACCOUNT `
    --role="roles/firebasecloudmessaging.admin" `
    --condition=None 2>$null | Out-Null

gcloud projects add-iam-policy-binding $PROJECT_ID `
    --member=$SERVICE_ACCOUNT `
    --role="roles/cloudtasks.enqueuer" `
    --condition=None 2>$null | Out-Null

gcloud projects add-iam-policy-binding $PROJECT_ID `
    --member=$SERVICE_ACCOUNT `
    --role="roles/pubsub.publisher" `
    --condition=None 2>$null | Out-Null

gcloud iam service-accounts add-iam-policy-binding $SA_EMAIL `
    --member=$SERVICE_ACCOUNT `
    --role="roles/iam.serviceAccountUser" `
    --project=$PROJECT_ID 2>$null | Out-Null

gcloud projects add-iam-policy-binding $PROJECT_ID `
    --member=$PUBSUB_SA `
    --role="roles/iam.serviceAccountTokenCreator" `
    --condition=None 2>$null | Out-Null

Write-Host "    IAM bindings confirmed." -ForegroundColor Green

# 3. Ensure Cloud Tasks Queue exists
Write-Host "`n==> Ensuring Cloud Tasks queue '$CLOUD_TASKS_QUEUE' exists..." -ForegroundColor Cyan
$prevPref = $ErrorActionPreference
$ErrorActionPreference = "Continue"
gcloud tasks queues describe $CLOUD_TASKS_QUEUE --location=$REGION --project=$PROJECT_ID 2>$null | Out-Null
$queueExists = ($LASTEXITCODE -eq 0)
$ErrorActionPreference = $prevPref

if (-not $queueExists) {
    gcloud tasks queues create $CLOUD_TASKS_QUEUE `
        --location=$REGION `
        --project=$PROJECT_ID `
        --max-attempts=3 `
        --max-dispatches-per-second=5
} else {
    Write-Host "    Queue '$CLOUD_TASKS_QUEUE' already exists." -ForegroundColor Green
}

# 4. Ensure Pub/Sub Topics exist with 30-day message retention
Write-Host "`n==> Ensuring Pub/Sub topics with $RETENTION_DURATION retention..." -ForegroundColor Cyan
Ensure-PubSubTopic -TopicName $TOPIC_ARTICLES -ProjectId $PROJECT_ID -RetentionDuration $RETENTION_DURATION
Ensure-PubSubTopic -TopicName $TOPIC_MATCHED -ProjectId $PROJECT_ID -RetentionDuration $RETENTION_DURATION
Ensure-PubSubTopic -TopicName $TOPIC_DLQ -ProjectId $PROJECT_ID -RetentionDuration $RETENTION_DURATION

gcloud pubsub topics add-iam-policy-binding $TOPIC_DLQ `
    --project=$PROJECT_ID `
    --member=$PUBSUB_SA `
    --role="roles/pubsub.publisher" 2>$null | Out-Null

Write-Host "    Topics configured ($TOPIC_ARTICLES, $TOPIC_MATCHED, $TOPIC_DLQ)." -ForegroundColor Green

# 5. Enable Firestore 30-day native TTL policies on expiresAt
Write-Host "`n==> Enabling Firestore TTL policies on 'expiresAt'..." -ForegroundColor Cyan
$prevPref = $ErrorActionPreference
$ErrorActionPreference = "Continue"
foreach ($colGroup in @("ingested_articles", "alerts", "evaluated_articles")) {
    gcloud firestore fields ttls update expiresAt `
        --collection-group=$colGroup `
        --database=$FIRESTORE_DATABASE `
        --project=$PROJECT_ID `
        --enable-ttl `
        --async 2>$null | Out-Null
}
$ErrorActionPreference = $prevPref
Write-Host "    Firestore TTL policies requested for ingested_articles, alerts, evaluated_articles." -ForegroundColor Green

# 6. Deploy dedicated Alerts Cloud Run service (IAM-protected + app-level OIDC defense-in-depth)
Write-Host "`n==> Building and deploying $ALERTS_SERVICE_NAME..." -ForegroundColor Cyan
$EnvMap = [ordered]@{
    APP_MODULE                      = "contentfirewall.alerts_service:app"
    PROVIDER                        = $PROVIDER
    GCP_PROJECT                     = $PROJECT_ID
    FIRESTORE_DATABASE              = $FIRESTORE_DATABASE
    FCM_PROJECT_ID                  = $FCM_PROJECT_ID
    ALERT_MAX_ARTICLES_PER_RUN      = $MAX_ARTICLES
    ALERT_MAX_NOTIFICATIONS_PER_RUN = $MAX_NOTIFS
    ALERT_DECISION_MODEL            = $DECISION_MODEL
    ALERT_PUSH_THRESHOLD            = $PUSH_THRESHOLD
    ALERT_INBOX_THRESHOLD           = $INBOX_THRESHOLD
    EVENT_BUS_BACKEND               = $EVENT_BUS_BACKEND
    RETENTION_DAYS                  = $RETENTION_DAYS
    PUBSUB_TOPIC_ARTICLES           = $TOPIC_ARTICLES
    PUBSUB_TOPIC_ALERTS_MATCHED     = $TOPIC_MATCHED
    REQUIRE_OIDC_AUTH               = "true"
    ALLOWED_INVOKER_EMAILS          = $SA_EMAIL
}
$EnvFile = Join-Path ([System.IO.Path]::GetTempPath()) ("contentfirewall-alerts-env-" + [Guid]::NewGuid().ToString("N") + ".yaml")
$YamlLines = foreach ($entry in $EnvMap.GetEnumerator()) {
    $escaped = ($entry.Value -replace "'", "''")
    "$($entry.Key): '$escaped'"
}
Set-Content -Path $EnvFile -Value $YamlLines -Encoding UTF8

try {
    gcloud run deploy $ALERTS_SERVICE_NAME `
        --source . `
        --project=$PROJECT_ID `
        --region=$REGION `
        --platform managed `
        --no-allow-unauthenticated `
        --set-secrets="OPENAI_API_KEY=${OPENAI_SECRET_NAME}:latest" `
        --env-vars-file="$EnvFile" `
        --memory $MEMORY `
        --cpu $CPU `
        --min-instances 0 `
        --max-instances $ALERTS_MAX_INSTANCES `
        --timeout 300
    if ($LASTEXITCODE -ne 0) {
        Write-Error "gcloud run deploy failed with exit code $LASTEXITCODE"
        exit $LASTEXITCODE
    }
} finally {
    Remove-Item -Path $EnvFile -ErrorAction SilentlyContinue
}

$ALERTS_URL = (gcloud run services describe $ALERTS_SERVICE_NAME --project=$PROJECT_ID --region=$REGION --format="value(status.url)" 2>$null).Trim()
if (-not $ALERTS_URL) {
    Write-Error "Failed to retrieve URL for $ALERTS_SERVICE_NAME."
    exit 1
}

# 7. Grant Cloud Run invoker permission to the service account (for Pub/Sub, Cloud Tasks, Scheduler)
Write-Host "`n==> Granting roles/run.invoker on $ALERTS_SERVICE_NAME to $SA_EMAIL..." -ForegroundColor Cyan
gcloud run services add-iam-policy-binding $ALERTS_SERVICE_NAME `
    --region=$REGION `
    --project=$PROJECT_ID `
    --member=$SERVICE_ACCOUNT `
    --role="roles/run.invoker" 2>$null | Out-Null

# 8. Configure OIDC-authenticated Pub/Sub Push Subscriptions
Write-Host "`n==> Configuring Pub/Sub OIDC push subscriptions..." -ForegroundColor Cyan
Ensure-PubSubPushSubscription `
    -SubName "contentfirewall-articles-decision-sub" `
    -TopicName $TOPIC_ARTICLES `
    -PushEndpoint "${ALERTS_URL}/pubsub/articles" `
    -ProjectId $PROJECT_ID `
    -SaEmail $SA_EMAIL `
    -Audience $ALERTS_URL `
    -DlqTopic $TOPIC_DLQ `
    -PubSubServiceAgent $PUBSUB_SA

Ensure-PubSubPushSubscription `
    -SubName "contentfirewall-alerts-fcm-sub" `
    -TopicName $TOPIC_MATCHED `
    -PushEndpoint "${ALERTS_URL}/pubsub/channels/fcm" `
    -ProjectId $PROJECT_ID `
    -SaEmail $SA_EMAIL `
    -Audience $ALERTS_URL `
    -DlqTopic $TOPIC_DLQ `
    -PubSubServiceAgent $PUBSUB_SA

Ensure-PubSubPushSubscription `
    -SubName "contentfirewall-alerts-webhook-sub" `
    -TopicName $TOPIC_MATCHED `
    -PushEndpoint "${ALERTS_URL}/pubsub/channels/webhook" `
    -ProjectId $PROJECT_ID `
    -SaEmail $SA_EMAIL `
    -Audience $ALERTS_URL `
    -DlqTopic $TOPIC_DLQ `
    -PubSubServiceAgent $PUBSUB_SA

Write-Host "    Push subscriptions configured." -ForegroundColor Green

# 9. Create or update Cloud Scheduler RSS relay job
Write-Host "`n==> Configuring Cloud Scheduler job '$SCHEDULER_JOB_NAME' ($ALERTS_SCHEDULE)..." -ForegroundColor Cyan
$TARGET_URI = "${ALERTS_URL}/tasks/relay-feeds"
$prevPref = $ErrorActionPreference
$ErrorActionPreference = "Continue"
gcloud scheduler jobs describe $SCHEDULER_JOB_NAME --location=$REGION --project=$PROJECT_ID 2>$null | Out-Null
$jobExists = ($LASTEXITCODE -eq 0)
$ErrorActionPreference = $prevPref

if ($jobExists) {
    gcloud scheduler jobs update http $SCHEDULER_JOB_NAME `
        --location=$REGION `
        --project=$PROJECT_ID `
        --schedule="$ALERTS_SCHEDULE" `
        --uri="$TARGET_URI" `
        --http-method=POST `
        --update-headers="Content-Type=application/json" `
        --message-body="{}" `
        --oidc-service-account-email=$SA_EMAIL `
        --oidc-token-audience=$ALERTS_URL `
        --attempt-deadline=300s
} else {
    gcloud scheduler jobs create http $SCHEDULER_JOB_NAME `
        --location=$REGION `
        --project=$PROJECT_ID `
        --schedule="$ALERTS_SCHEDULE" `
        --uri="$TARGET_URI" `
        --http-method=POST `
        --headers="Content-Type=application/json" `
        --message-body="{}" `
        --oidc-service-account-email=$SA_EMAIL `
        --oidc-token-audience=$ALERTS_URL `
        --attempt-deadline=300s
}

Write-Host "`n==================================================" -ForegroundColor Green
Write-Host "==> Alerts service & Pub/Sub Event Bus deployed!" -ForegroundColor Green
Write-Host "==> Alerts Service URL: $ALERTS_URL" -ForegroundColor Green
Write-Host "==> Pub/Sub Topics:     $TOPIC_ARTICLES, $TOPIC_MATCHED, $TOPIC_DLQ ($RETENTION_DURATION)" -ForegroundColor Green
Write-Host "==> Scheduler Job:      $SCHEDULER_JOB_NAME -> /tasks/relay-feeds ($ALERTS_SCHEDULE)" -ForegroundColor Green
Write-Host "==================================================" -ForegroundColor Green
