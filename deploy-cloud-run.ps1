# PowerShell deployment script for Google Cloud Run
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

$RAW_PROJECT = Get-ConfigValue "GCP_PROJECT"
if (-not $RAW_PROJECT) {
    $RAW_PROJECT = (gcloud config get-value project 2>$null)
    if ($RAW_PROJECT) {
        $RAW_PROJECT = $RAW_PROJECT.Trim()
    }
}

if (-not $RAW_PROJECT) {
    Write-Error "GCP project is not set. Run 'gcloud config set project <PROJECT_ID>', set `$env:GCP_PROJECT, or set GCP_PROJECT in cloud.config."
    exit 1
}

# Resolve the actual string Project ID (not the numeric Project Number)
$PROJECT_INFO = (gcloud projects describe $RAW_PROJECT --format="json" | ConvertFrom-Json)
$PROJECT_ID = $PROJECT_INFO.projectId
$PROJECT_NUM = $PROJECT_INFO.projectNumber

$REGION = Get-ConfigValue "GCP_REGION" "us-central1"
$SERVICE_NAME = Get-ConfigValue "CLOUD_RUN_SERVICE_NAME" "contentfirewall"
$ALERTS_SERVICE_NAME = Get-ConfigValue "ALERTS_SERVICE_NAME" "contentfirewall-alerts"
$ALERTS_SERVICE_URL = Get-ConfigValue "ALERTS_SERVICE_URL"
$CLOUD_TASKS_QUEUE = Get-ConfigValue "CLOUD_TASKS_QUEUE" "contentfirewall-alerts-queue"
$CLIENT_ID = Get-ConfigValue "GOOGLE_CLIENT_ID"
$ALLOWED_USERS = Get-ConfigValue "ALLOWED_USERS"
$FIRESTORE_DATABASE = Get-ConfigValue "FIRESTORE_DATABASE"
$OPENAI_SECRET_NAME = Get-ConfigValue "OPENAI_SECRET_NAME"
$PROVIDER = Get-ConfigValue "PROVIDER" "openai"
$MEMORY = Get-ConfigValue "CLOUD_RUN_MEMORY" "512Mi"
$CPU = Get-ConfigValue "CLOUD_RUN_CPU" "1"
$MIN_INSTANCES = Get-ConfigValue "CLOUD_RUN_MIN_INSTANCES" "0"
$MAX_INSTANCES = Get-ConfigValue "CLOUD_RUN_MAX_INSTANCES" "5"

if (-not $ALERTS_SERVICE_URL) {
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $detectedAlertsUrl = (gcloud run services describe $ALERTS_SERVICE_NAME --project=$PROJECT_ID --region=$REGION --format="value(status.url)" 2>$null)
    $ErrorActionPreference = $prevPref
    if ($detectedAlertsUrl) {
        $ALERTS_SERVICE_URL = $detectedAlertsUrl.Trim()
    }
}

$Missing = @()
if (-not $CLIENT_ID) { $Missing += "GOOGLE_CLIENT_ID" }
if (-not $ALLOWED_USERS) { $Missing += "ALLOWED_USERS" }
if (-not $FIRESTORE_DATABASE) { $Missing += "FIRESTORE_DATABASE" }
if (-not $OPENAI_SECRET_NAME) { $Missing += "OPENAI_SECRET_NAME" }
if ($Missing.Count -gt 0) {
    Write-Error "Missing required cloud config values: $($Missing -join ', '). Copy cloud.config.example to cloud.config and populate them (or set them as environment variables)."
    exit 1
}

Write-Host "==> Deploying $SERVICE_NAME to Google Cloud Run..." -ForegroundColor Cyan
Write-Host "    Config File:    $ConfigPath"
Write-Host "    Project ID:     $PROJECT_ID"
Write-Host "    Project Number: $PROJECT_NUM"
Write-Host "    Region:         $REGION"
Write-Host "    Firestore DB:   $FIRESTORE_DATABASE"
Write-Host "    Secret Name:    $OPENAI_SECRET_NAME"
Write-Host "    Allowed Users:  $ALLOWED_USERS"

# 1. Enable Required Google Cloud APIs
Write-Host "`n==> Enabling required Cloud APIs..." -ForegroundColor Cyan
gcloud services enable `
    run.googleapis.com `
    firestore.googleapis.com `
    secretmanager.googleapis.com `
    cloudbuild.googleapis.com `
    artifactregistry.googleapis.com `
    --project=$PROJECT_ID

# 2. Ensure Cloud Run Compute Service Account can access the OpenAI API key secret
Write-Host "`n==> Granting Cloud Run service account access to secret '$OPENAI_SECRET_NAME'..." -ForegroundColor Cyan
$SERVICE_ACCOUNT = "serviceAccount:${PROJECT_NUM}-compute@developer.gserviceaccount.com"
gcloud secrets add-iam-policy-binding $OPENAI_SECRET_NAME `
    --member=$SERVICE_ACCOUNT `
    --role="roles/secretmanager.secretAccessor" `
    --project=$PROJECT_ID 2>$null | Out-Null

Write-Host "    Access confirmed for $SERVICE_ACCOUNT" -ForegroundColor Green

# 3. Deploy to Cloud Run
Write-Host "`n==> Building and deploying Cloud Run service..." -ForegroundColor Cyan
$SA_EMAIL = "${PROJECT_NUM}-compute@developer.gserviceaccount.com"
$EnvMap = [ordered]@{
    APP_MODULE         = "contentfirewall.web:app"
    PROVIDER           = $PROVIDER
    GCP_PROJECT        = $PROJECT_ID
    FIRESTORE_DATABASE = $FIRESTORE_DATABASE
    ALLOWED_USERS      = $ALLOWED_USERS
    GOOGLE_CLIENT_ID   = $CLIENT_ID
}
if ($ALERTS_SERVICE_URL) {
    $EnvMap["ALERTS_SERVICE_URL"] = $ALERTS_SERVICE_URL
    $EnvMap["CLOUD_TASKS_QUEUE"] = $CLOUD_TASKS_QUEUE
    $EnvMap["CLOUD_TASKS_LOCATION"] = $REGION
    $EnvMap["CLOUD_TASKS_SERVICE_ACCOUNT"] = $SA_EMAIL
    Write-Host "    Alerts Worker:  $ALERTS_SERVICE_URL (queue: $CLOUD_TASKS_QUEUE)" -ForegroundColor Green
}

$EnvFile = Join-Path ([System.IO.Path]::GetTempPath()) ("contentfirewall-env-" + [Guid]::NewGuid().ToString("N") + ".yaml")
$YamlLines = foreach ($entry in $EnvMap.GetEnumerator()) {
    $escaped = ($entry.Value -replace "'", "''")
    "$($entry.Key): '$escaped'"
}
Set-Content -Path $EnvFile -Value $YamlLines -Encoding UTF8

try {
    gcloud run deploy $SERVICE_NAME `
        --source . `
        --project=$PROJECT_ID `
        --region=$REGION `
        --platform managed `
        --allow-unauthenticated `
        --set-secrets="OPENAI_API_KEY=${OPENAI_SECRET_NAME}:latest" `
        --env-vars-file="$EnvFile" `
        --memory $MEMORY `
        --cpu $CPU `
        --min-instances $MIN_INSTANCES `
        --max-instances $MAX_INSTANCES
    if ($LASTEXITCODE -ne 0) {
        Write-Error "gcloud run deploy failed with exit code $LASTEXITCODE"
        exit $LASTEXITCODE
    }
} finally {
    Remove-Item -Path $EnvFile -ErrorAction SilentlyContinue
}

# 4. Output Service URL
$URL = (gcloud run services describe $SERVICE_NAME --project=$PROJECT_ID --region=$REGION --format="value(status.url)" 2>$null)
if ($URL) {
    $URL = $URL.Trim()
    Write-Host "`n==================================================" -ForegroundColor Green
    Write-Host "==> Successfully deployed to Cloud Run!" -ForegroundColor Green
    Write-Host "==> Service URL: $URL" -ForegroundColor Green
    Write-Host "==> Update CLOUD_RUN_BASE_URL in cloud.config to: $URL" -ForegroundColor Yellow
    Write-Host "==================================================" -ForegroundColor Green
} else {
    Write-Warning "Cloud Run service deployment finished, but could not retrieve URL automatically."
}
