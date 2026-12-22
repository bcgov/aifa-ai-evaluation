variable "subscription_id" {
  description = "Azure subscription ID used for the ACA deployment."
  type        = string
  default     = ""
}

variable "tenant_id" {
  description = "Azure tenant ID used for OIDC auth."
  type        = string
  default     = ""
}

variable "client_id" {
  description = "Azure client ID used by OIDC login. Leave blank for Azure CLI auth."
  type        = string
  default     = ""
}

variable "use_oidc" {
  description = "Use OIDC in GitHub Actions when authenticating to Azure."
  type        = bool
  default     = true
}

variable "location" {
  description = "Azure region for the resource group and Container Apps environment."
  type        = string
  default     = "eastus"
}

variable "resource_group_name" {
  description = "Resource group for the PyRIT ACA deployment."
  type        = string
  default     = "nr-ai-form-dev"
}

variable "environment_name" {
  description = "Container Apps environment name."
  type        = string
  default     = "nraif-671b-dev-dev-containerenv"
}

variable "container_app_name" {
  description = "Name of the single multi-container ACA that hosts frontend, PyRIT, and Promptfoo."
  type        = string
  default     = "ca-aifa-pyrit-dev"
}

variable "container_registry_enabled" {
  description = "Whether to provision and use an Azure Container Registry for the Container App. Set false when using external registries such as GHCR."
  type        = bool
  default     = true
}

variable "container_registry_name" {
  description = "Azure Container Registry name, must be globally unique."
  type        = string
  default     = "aifaevaldevacr"
}

variable "image_registry" {
  description = "Image registry host, for example ghcr.io. If blank, defaults to the Azure Container Registry login server."
  type        = string
  default     = ""
}

variable "pyrit_image_name" {
  description = "Image repository name for the PyRIT service, such as bcgov/aifa-ai-evaluation-pyrit."
  type        = string
  default     = "aifa-ai-evaluation-pyrit"
}

variable "frontend_image_name" {
  description = "Image repository name for the frontend service."
  type        = string
  default     = "aifa-ai-evaluation-frontend"
}

variable "promptfoo_image_name" {
  description = "Image repository name for the Promptfoo service."
  type        = string
  default     = "aifa-ai-evaluation-promptfoo"
}

variable "image_tag" {
  description = "Shared image tag for the multi-container service set."
  type        = string
  default     = "latest"
}

variable "registry_server" {
  description = "External registry server to use when container_registry_enabled is false. Example: ghcr.io"
  type        = string
  default     = ""
}

variable "registry_username" {
  description = "Username for the external registry connection."
  type        = string
  default     = ""
}

variable "registry_password" {
  description = "Long-lived password/token for a private external registry; leave empty for public images. Container Apps reuses it for every later pull (restarts, scale-out), so never pass the workflow's GITHUB_TOKEN, which is revoked when the job ends."
  type        = string
  default     = ""
  sensitive   = true
}

variable "app_env" {
  description = "Environment label used by the app."
  type        = string
  default     = "dev"
}

variable "backend_api_url" {
  description = "Hosted AI Form Assist backend endpoint used by the evaluation app."
  type        = string
  default     = "http://localhost:8000"
}

variable "promptfoo_run_token" {
  description = "Optional token required to invoke the Promptfoo runner endpoint."
  type        = string
  default     = ""
  sensitive   = true
}

variable "backend_api_timeout" {
  description = "Timeout in seconds used for backend requests."
  type        = number
  default     = 30
}

variable "backend_client_id" {
  description = "AIFA backend client ID injected into the evaluation containers."
  type        = string
  sensitive   = true

  validation {
    condition     = length(trimspace(var.backend_client_id)) > 0
    error_message = "backend_client_id must be provided (set the BACKEND_CLIENT_ID GitHub secret)."
  }
}

variable "oidc_discovery_url" {
  description = "Keycloak realm discovery URL used for UI sign-in, e.g. https://<host>/auth/realms/<realm>/.well-known/openid-configuration."
  type        = string

  validation {
    condition     = strcontains(var.oidc_discovery_url, "/realms/")
    error_message = "oidc_discovery_url must be a Keycloak realm discovery URL (set the OIDC_DISCOVERY_URL GitHub variable)."
  }
}

variable "oidc_client_id" {
  description = "Keycloak public client ID used for UI sign-in (PKCE, no client secret)."
  type        = string

  validation {
    condition     = length(trimspace(var.oidc_client_id)) > 0
    error_message = "oidc_client_id must be provided (set the OIDC_CLIENT_ID GitHub variable)."
  }
}

variable "oidc_required_role" {
  description = "Keycloak role a user needs to use the app."
  type        = string
  default     = "rtaas-user"

  validation {
    condition     = length(trimspace(var.oidc_required_role)) > 0
    error_message = "oidc_required_role must not be empty."
  }
}

variable "auth_session_container_name" {
  description = "Blob container (on the azure_storage_connection_string account) that holds SSO sessions shared across replicas."
  type        = string
  default     = "auth-sessions"
}

variable "audit_llm_api_key" {
  description = "Azure OpenAI API key."
  type        = string
  default     = ""
  sensitive   = true
}

variable "audit_llm_endpoint" {
  description = "Azure OpenAI resource root URL."
  type        = string
  default     = ""
}

variable "audit_llm_api_version" {
  description = "Azure OpenAI API version."
  type        = string
  default     = "2025-01-01-preview"
}

variable "audit_llm_deployment" {
  description = "Deployment name for the main Azure OpenAI model."
  type        = string
  default     = "gpt-4"
}

variable "adversarial_openai_api_key" {
  description = "API key for the adversarial Azure OpenAI endpoint."
  type        = string
  default     = ""
  sensitive   = true
}

variable "adversarial_openai_endpoint" {
  description = "Endpoint for adversarial prompting."
  type        = string
  default     = ""
}

variable "adversarial_openai_deployment" {
  description = "Deployment name for the adversarial model."
  type        = string
  default     = "gpt-4"
}

variable "azure_storage_connection_string" {
  description = "Optional Azure Blob Storage connection string for report persistence. Leave empty to use local results files."
  type        = string
  default     = ""
  sensitive   = true
}

variable "pyrit_results_container_name" {
  description = "Blob container for PyRIT reports."
  type        = string
  default     = "pyrit-results"
}

variable "pyrit_data_container_name" {
  description = "Blob container for PyRIT test cases (red_team_test_cases.json)."
  type        = string
  default     = "pyrit-data"
}

variable "promptfoo_results_container_name" {
  description = "Blob container for promptfoo results and generated configs."
  type        = string
  default     = "promptfoo-results"
}

variable "promptfoo_data_container_name" {
  description = "Blob container for promptfoo test data (promptfoo_tests_cases.yaml)."
  type        = string
  default     = "promptfoo-data"
}

check "storage_containers_are_distinct" {
  assert {
    condition = length(distinct([
      var.pyrit_results_container_name, var.pyrit_data_container_name,
      var.promptfoo_results_container_name, var.promptfoo_data_container_name,
    ])) == 4
    error_message = "PyRIT and promptfoo data/results containers must all have different names."
  }
}

variable "common_tags" {
  description = "Resource tags for ACA deployment."
  type        = map(string)
  default = {
    application = "aifa-ai-evaluation"
    workload    = "pyrit"
    managed_by  = "terraform"
    environment = "dev"
  }
}
