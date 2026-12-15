variable "subscription_id" {
  description = "Azure subscription ID (az account show --query id -o tsv)."
  type        = string
}

variable "location" {
  description = "Azure region."
  type        = string
  default     = "eastus"
}

variable "prefix" {
  description = "Short name used in every resource name."
  type        = string
  default     = "grizzlyrev"
}

variable "alert_email" {
  description = "Where budget alerts are sent."
  type        = string
}

variable "budget_amount" {
  description = "Monthly budget for this resource group, in USD. Alerts fire at 50/80/100%."
  type        = number
  default     = 1
}

variable "intake_image_tag" {
  description = "Tag of the intake image in the container registry (e.g. the git commit SHA). Empty on the bootstrap apply."
  type        = string
  default     = ""
}

variable "worker_secret_days" {
  description = "Days until the laptop worker's client secret expires."
  type        = number
  default     = 90
}

locals {
  tags = {
    project    = "grizzly-review"
    managed-by = "terraform"
    env        = "dev"
  }
}
