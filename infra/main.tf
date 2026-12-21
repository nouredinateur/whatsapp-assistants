# Sketch of the Google Cloud resources. Not applied: `terraform validate` runs in CI.
#
# Flow: Meta WhatsApp Cloud API -> HTTPS -> Cloud Run service "whatsapp-assistants" (runs as its own service account)
#       -> Gemini API (intent), Cloud SQL (quotes, stock, send log), GCS (prescription PDFs).

terraform {
  required_version = ">= 1.6"
  required_providers {
    google = { source = "hashicorp/google", version = "~> 6.0" }
  }
}

variable "project_id" { type = string }
variable "region" {
  type    = string
  default = "europe-west1"
}
variable "piolet_phone_number_id" {
  type        = string
  description = "Meta phone number ID of PIOLET's WhatsApp number (exercise 1)"
}
variable "image" {
  type        = string
  description = "Image built by CI, e.g. europe-west1-docker.pkg.dev/<project>/apps/whatsapp-assistants:<sha>"
}

provider "google" {
  project = var.project_id
  region  = var.region
}

# Runtime identity of the service. It gets only what the app needs.
resource "google_service_account" "app" {
  account_id   = "whatsapp-assistants"
  display_name = "WhatsApp assistants (Cloud Run runtime)"
}

# Secrets are created outside Terraform (values never in state): meta-access-token,
# meta-app-secret, meta-verify-token, gemini-api-key, database-url.
locals {
  secrets = {
    META_ACCESS_TOKEN = "meta-access-token"
    META_APP_SECRET   = "meta-app-secret"
    META_VERIFY_TOKEN = "meta-verify-token"
    GEMINI_API_KEY    = "gemini-api-key"
    DATABASE_URL      = "database-url"
  }
}

# Link 1: the service account may read each secret, and nothing else in Secret Manager.
resource "google_secret_manager_secret_iam_member" "app_reads_secrets" {
  for_each  = local.secrets
  secret_id = each.value
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.app.email}"
}

resource "google_cloud_run_v2_service" "app" {
  name     = "whatsapp-assistants"
  location = var.region
  ingress  = "INGRESS_TRAFFIC_ALL" # Meta must reach the webhooks; every POST is signature-checked.

  template {
    # Link 2: the service runs as the service account above.
    service_account = google_service_account.app.email

    scaling {
      min_instance_count = 0
      max_instance_count = 1 # the per-client lock in ex1 is in-process (see README, limits)
    }

    containers {
      image = var.image
      resources {
        limits = { cpu = "2", memory = "2Gi" } # local Whisper model for voice notes
      }
      env {
        name  = "PIOLET_PHONE_NUMBER_ID"
        value = var.piolet_phone_number_id
      }
      dynamic "env" {
        for_each = local.secrets
        content {
          name = env.key
          value_source {
            secret_key_ref {
              secret  = env.value
              version = "latest"
            }
          }
        }
      }
    }
  }

  depends_on = [google_secret_manager_secret_iam_member.app_reads_secrets]
}

# Meta calls the webhooks without Google credentials, so the service is public.
resource "google_cloud_run_v2_service_iam_member" "public" {
  name     = google_cloud_run_v2_service.app.name
  location = var.region
  role     = "roles/run.invoker"
  member   = "allUsers"
}

output "webhook_ex1" { value = "${google_cloud_run_v2_service.app.uri}/ex1/webhook" }
output "webhook_ex2" { value = "${google_cloud_run_v2_service.app.uri}/ex2/webhook" }

# ---- Other resources, described only ------------------------------------------------------------
#
# google_artifact_registry_repository "apps"
#   Role: stores the image that CI builds. Depends on nothing. CI pushes to it; Cloud Run pulls from it
#   (the Cloud Run service agent needs roles/artifactregistry.reader).
#
# google_sql_database_instance "main" (Postgres 16, db-f1-micro) + google_sql_database + google_sql_user
#   Role: quotes, stock, processed message IDs, prescription send log (unique keys do the dedup).
#   Depends on: the service account gets roles/cloudsql.client; the service adds
#   template.volumes { cloud_sql_instance { instances = [connection_name] } }. DATABASE_URL secret points to it.
#
# google_storage_bucket "prescriptions" (uniform access, versioning on)
#   Role: the doctor's prescription PDFs and config/doctor.yaml, editable without a deploy.
#   Depends on: the service account gets roles/storage.objectViewer on this bucket only; the service
#   mounts it read-only (template.volumes { gcs { bucket, read_only = true } }) and sets DOCTOR_CONFIG.
#
# google_storage_bucket "received-results" (lifecycle delete after N days, CMEK if required)
#   Role: lab results that patients send (health data). Service account: roles/storage.objectCreator.
#
# google_project_service for run, secretmanager, sqladmin, artifactregistry: enabled before all of the above.
