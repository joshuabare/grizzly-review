output "resource_group" {
  value = azurerm_resource_group.main.name
}

output "acr_name" {
  value = azurerm_container_registry.main.name
}

output "acr_login_server" {
  value = azurerm_container_registry.main.login_server
}

output "key_vault_name" {
  value = azurerm_key_vault.main.name
}

output "webhook_url" {
  description = "Paste into the GitHub App's Webhook URL."
  value       = try("https://${azurerm_container_app.intake[0].ingress[0].fqdn}/webhooks", "(created in DEPLOY.md step 5)")
}

output "servicebus_fqdn" {
  value = "${azurerm_servicebus_namespace.main.name}.servicebus.windows.net"
}

output "servicebus_queue" {
  value = azurerm_servicebus_queue.jobs.name
}

output "worker_tenant_id" {
  value = data.azurerm_client_config.current.tenant_id
}

output "worker_client_id" {
  value = azuread_application.worker.client_id
}

output "worker_client_secret" {
  description = "Receive-only credential for the laptop worker. Read with: terraform output -raw worker_client_secret"
  value       = azuread_application_password.worker.value
  sensitive   = true
}
