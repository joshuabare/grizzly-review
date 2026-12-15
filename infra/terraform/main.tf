# grizzly-review, Option C: the intake runs in Azure, the review worker runs on
# a laptop and PULLS jobs from Service Bus. Nothing in Azure connects to the laptop.
#
#   GitHub ─webhook─▶ Container App (intake) ─send─▶ Service Bus queue ◀─receive─ laptop worker
#
# Identities and permissions (least privilege, no keys or connection strings):
#   intake (managed identity):   AcrPull on the registry, read the one Key Vault secret,
#                                SEND to the one queue
#   worker (service principal):  RECEIVE from the one queue. Nothing else.
#   you (az login):              manage secrets in the Key Vault

data "azurerm_client_config" "current" {}

resource "random_string" "suffix" {
  length  = 6
  upper   = false
  special = false
}

locals {
  name = "${var.prefix}-${random_string.suffix.result}"
  # ACR names: letters and digits only.
  acr_name = "${replace(var.prefix, "-", "")}${random_string.suffix.result}"
}

resource "azurerm_resource_group" "main" {
  name     = "rg-${local.name}"
  location = var.location
  tags     = local.tags
}

# ---------------------------------------------------------------- monitoring
resource "azurerm_log_analytics_workspace" "main" {
  name                = "log-${local.name}"
  resource_group_name = azurerm_resource_group.main.name
  location            = azurerm_resource_group.main.location
  sku                 = "PerGB2018"
  retention_in_days   = 30
  tags                = local.tags
}

# ---------------------------------------------------------- container registry
resource "azurerm_container_registry" "main" {
  name                = "acr${local.acr_name}"
  resource_group_name = azurerm_resource_group.main.name
  location            = azurerm_resource_group.main.location
  sku                 = "Basic"
  admin_enabled       = false # pulls use the intake's managed identity, never a password
  tags                = local.tags
}

# ------------------------------------------------------------------ Key Vault
resource "azurerm_key_vault" "main" {
  name                       = "kv-${local.name}"
  resource_group_name        = azurerm_resource_group.main.name
  location                   = azurerm_resource_group.main.location
  tenant_id                  = data.azurerm_client_config.current.tenant_id
  sku_name                   = "standard"
  rbac_authorization_enabled = true
  purge_protection_enabled   = false # demo: allows clean destroy; production would enable it
  soft_delete_retention_days = 7
  tags                       = local.tags
}

# You (the person running Terraform) can set and rotate secret values.
resource "azurerm_role_assignment" "me_kv_secrets_officer" {
  scope                = azurerm_key_vault.main.id
  role_definition_name = "Key Vault Secrets Officer"
  principal_id         = data.azurerm_client_config.current.object_id
}

resource "time_sleep" "kv_rbac" {
  depends_on      = [azurerm_role_assignment.me_kv_secrets_officer]
  create_duration = "60s" # Azure role assignments take a little while to apply
}

# Terraform creates the secret with a placeholder and never manages its value,
# so the real webhook secret never appears in Terraform state or in Git.
# Set the real value with `az keyvault secret set` (DEPLOY.md, step 5).
resource "azurerm_key_vault_secret" "webhook" {
  name         = "github-webhook-secret"
  value        = "placeholder-set-with-az-cli"
  key_vault_id = azurerm_key_vault.main.id
  content_type = "GitHub App webhook secret"
  depends_on   = [time_sleep.kv_rbac]

  lifecycle {
    ignore_changes = [value]
  }
}

# ---------------------------------------------------------------- Service Bus
resource "azurerm_servicebus_namespace" "main" {
  name                = "sb-${local.name}"
  resource_group_name = azurerm_resource_group.main.name
  location            = azurerm_resource_group.main.location
  sku                 = "Basic"
  local_auth_enabled  = false # no SAS keys or connection strings: identity-based access only
  minimum_tls_version = "1.2"
  tags                = local.tags
}

resource "azurerm_servicebus_queue" "jobs" {
  name                = "review-jobs"
  namespace_id        = azurerm_servicebus_namespace.main.id
  max_delivery_count  = 5      # after 5 failed attempts a ticket moves to the dead-letter queue
  lock_duration       = "PT2M" # the worker also renews the lock while it reviews
  default_message_ttl = "P1D"  # unclaimed tickets expire after a day
}

# --------------------------------------------------- intake identity + roles
resource "azurerm_user_assigned_identity" "intake" {
  name                = "id-intake-${local.name}"
  resource_group_name = azurerm_resource_group.main.name
  location            = azurerm_resource_group.main.location
  tags                = local.tags
}

resource "azurerm_role_assignment" "intake_acr_pull" {
  scope                = azurerm_container_registry.main.id
  role_definition_name = "AcrPull"
  principal_id         = azurerm_user_assigned_identity.intake.principal_id
}

resource "azurerm_role_assignment" "intake_kv_secret" {
  scope                = azurerm_key_vault_secret.webhook.resource_versionless_id # this one secret only
  role_definition_name = "Key Vault Secrets User"
  principal_id         = azurerm_user_assigned_identity.intake.principal_id
}

resource "azurerm_role_assignment" "intake_sb_send" {
  scope                = azurerm_servicebus_queue.jobs.id
  role_definition_name = "Azure Service Bus Data Sender"
  principal_id         = azurerm_user_assigned_identity.intake.principal_id
}

resource "time_sleep" "intake_rbac" {
  depends_on = [
    azurerm_role_assignment.intake_acr_pull,
    azurerm_role_assignment.intake_kv_secret,
    azurerm_role_assignment.intake_sb_send,
  ]
  create_duration = "90s"
}

# ------------------------------------------- laptop worker identity (receive-only)
resource "azuread_application" "worker" {
  display_name = "${local.name}-worker"
}

resource "azuread_service_principal" "worker" {
  client_id = azuread_application.worker.client_id
}

resource "time_offset" "worker_secret_expiry" {
  offset_days = var.worker_secret_days
}

resource "azuread_application_password" "worker" {
  application_id = azuread_application.worker.id
  display_name   = "laptop-worker"
  end_date       = time_offset.worker_secret_expiry.rfc3339
}

resource "azurerm_role_assignment" "worker_sb_receive" {
  scope                = azurerm_servicebus_queue.jobs.id # this one queue only
  role_definition_name = "Azure Service Bus Data Receiver"
  principal_id         = azuread_service_principal.worker.object_id
}

# --------------------------------------------------------------- Container App
resource "azurerm_container_app_environment" "main" {
  name                       = "cae-${local.name}"
  resource_group_name        = azurerm_resource_group.main.name
  location                   = azurerm_resource_group.main.location
  log_analytics_workspace_id = azurerm_log_analytics_workspace.main.id
  tags                       = local.tags
}

resource "azurerm_container_app" "intake" {
  # Created on the second apply, once an image has been pushed (DEPLOY.md, step 4).
  count = var.intake_image_tag == "" ? 0 : 1

  name                         = "ca-intake-${random_string.suffix.result}"
  resource_group_name          = azurerm_resource_group.main.name
  container_app_environment_id = azurerm_container_app_environment.main.id
  revision_mode                = "Single"
  tags                         = local.tags
  depends_on                   = [time_sleep.intake_rbac]

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.intake.id]
  }

  registry {
    server   = azurerm_container_registry.main.login_server
    identity = azurerm_user_assigned_identity.intake.id
  }

  secret {
    name                = "github-webhook-secret"
    key_vault_secret_id = azurerm_key_vault_secret.webhook.versionless_id
    identity            = azurerm_user_assigned_identity.intake.id
  }

  ingress {
    external_enabled = true # the only public endpoint: GitHub posts webhooks here
    target_port      = 8000
    transport        = "auto"
    traffic_weight {
      latest_revision = true
      percentage      = 100
    }
  }

  template {
    min_replicas = 1 # stays warm: GitHub only waits ~10s for a webhook reply
    max_replicas = 1 # hard cap: a flood of junk requests can't scale up cost

    container {
      name   = "intake"
      image  = "${azurerm_container_registry.main.login_server}/grizzly-review-intake:${var.intake_image_tag}"
      cpu    = 0.25
      memory = "0.5Gi"

      env {
        name        = "GR_GITHUB_WEBHOOK_SECRET"
        secret_name = "github-webhook-secret"
      }
      env {
        name  = "GR_QUEUE_BACKEND"
        value = "servicebus"
      }
      env {
        name  = "GR_SERVICEBUS_FQDN"
        value = "${azurerm_servicebus_namespace.main.name}.servicebus.windows.net"
      }
      env {
        name  = "GR_SERVICEBUS_QUEUE"
        value = azurerm_servicebus_queue.jobs.name
      }
      env {
        # Tells DefaultAzureCredential which managed identity to use.
        name  = "AZURE_CLIENT_ID"
        value = azurerm_user_assigned_identity.intake.client_id
      }
      env {
        name  = "GR_AUDIT_DB_PATH"
        value = "/app/data/audit.db" # ephemeral in this version; PostgreSQL is planned
      }

      liveness_probe {
        transport = "HTTP"
        path      = "/health"
        port      = 8000
      }
      readiness_probe {
        transport = "HTTP"
        path      = "/health"
        port      = 8000
      }
    }
  }
}

# -------------------------------------------------------------------- budget
resource "azurerm_consumption_budget_resource_group" "main" {
  name              = "budget-${local.name}"
  resource_group_id = azurerm_resource_group.main.id
  amount            = var.budget_amount
  time_grain        = "Monthly"

  time_period {
    start_date = formatdate("YYYY-MM-01'T'00:00:00Z", timestamp())
  }

  dynamic "notification" {
    for_each = [50, 80, 100]
    content {
      enabled        = true
      threshold      = notification.value
      operator       = "GreaterThanOrEqualTo"
      threshold_type = "Actual"
      contact_emails = [var.alert_email]
    }
  }

  lifecycle {
    ignore_changes = [time_period]
  }
}
