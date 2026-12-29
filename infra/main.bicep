// ShelfSignal AI — Azure deployment kit (Phase 5).
// STATUS: written and statically checked locally; NOT deployed, NOT measured
// on Azure. Deploying creates billable resources and needs separate approval.
// No secrets in this file or the parameter file: use managed identities and
// Key Vault references at deploy time. Synthetic Walmart-style data only.

@description('Azure region for all resources')
param location string = resourceGroup().location

@description('Short prefix for resource names (lowercase, no spaces)')
@minLength(3)
@maxLength(12)
param namePrefix string = 'shelfsignal'

@description('Environment tag: dev | test | prod')
@allowed(['dev', 'test', 'prod'])
param environment string = 'dev'

@description('Container image for the dashboard/agent API (build and push first)')
param apiImage string = 'mcr.microsoft.com/azuredocs/containerapps-helloworld:latest'

@description('Event Hubs throughput units (dev default; scale for 100M+/day)')
@minValue(1)
@maxValue(40)
param eventHubThroughputUnits int = 2

@description('Azure OpenAI model deployment name to create')
param openAiDeploymentName string = 'gpt-4o'

var suffix = uniqueString(resourceGroup().id, namePrefix, environment)
var tags = {
  project: 'shelfsignal-ai'
  environment: environment
  data: 'synthetic-walmart-style'
}

// ---------- Observability ----------
resource logAnalytics 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: '${namePrefix}-logs-${suffix}'
  location: location
  tags: tags
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: 30
  }
}

resource appInsights 'Microsoft.Insights/components@2020-02-02' = {
  name: '${namePrefix}-appi-${suffix}'
  location: location
  tags: tags
  kind: 'web'
  properties: {
    Application_Type: 'web'
    WorkspaceResourceId: logAnalytics.id
  }
}

// ---------- Security ----------
resource keyVault 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: take('${namePrefix}-kv-${suffix}', 24)
  location: location
  tags: tags
  properties: {
    sku: { family: 'A', name: 'standard' }
    tenantId: subscription().tenantId
    enableRbacAuthorization: true
    enableSoftDelete: true
    softDeleteRetentionInDays: 7
    publicNetworkAccess: 'Enabled' // tighten to private endpoints in prod
  }
}

// ---------- Storage: ADLS Gen2 lakehouse (Bronze/Silver/Gold containers) ----------
resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: take(toLower('${namePrefix}lake${suffix}'), 24)
  location: location
  tags: tags
  sku: { name: 'Standard_LRS' }
  kind: 'StorageV2'
  properties: {
    isHnsEnabled: true // ADLS Gen2 hierarchical namespace
    minimumTlsVersion: 'TLS1_2'
    allowBlobPublicAccess: false
    supportsHttpsTrafficOnly: true
  }
}

resource blobService 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' = {
  parent: storage
  name: 'default'
}

resource containers 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = [
  for layer in ['bronze', 'silver', 'gold', 'quarantine', 'checkpoints']: {
    parent: blobService
    name: layer
    properties: { publicAccess: 'None' }
  }
]

// ---------- Streaming ingestion: Event Hubs ----------
resource eventHubsNs 'Microsoft.EventHub/namespaces@2024-01-01' = {
  name: '${namePrefix}-eh-${suffix}'
  location: location
  tags: tags
  sku: { name: 'Standard', tier: 'Standard', capacity: eventHubThroughputUnits }
  properties: {
    isAutoInflateEnabled: true
    maximumThroughputUnits: 40
    kafkaEnabled: false // Azure-only design: native Event Hubs protocol
  }
}

resource retailEvents 'Microsoft.EventHub/namespaces/eventhubs@2024-01-01' = {
  parent: eventHubsNs
  name: 'retail-events'
  properties: {
    partitionCount: 32 // partition by store_id hash at the producer
    messageRetentionInDays: 7
  }
}

resource databricksConsumer 'Microsoft.EventHub/namespaces/eventhubs/consumergroups@2024-01-01' = {
  parent: retailEvents
  name: 'databricks-streaming'
  properties: {}
}

// ---------- Compute: Databricks (Structured Streaming + Delta) ----------
resource databricks 'Microsoft.Databricks/workspaces@2024-05-01' = {
  name: '${namePrefix}-dbw-${suffix}'
  location: location
  tags: tags
  sku: { name: 'premium' } // Unity Catalog
  properties: {
    managedResourceGroupId: '${subscription().id}/resourceGroups/${namePrefix}-dbw-managed-${suffix}'
  }
}

// ---------- Batch orchestration: Data Factory (master data only) ----------
resource dataFactory 'Microsoft.DataFactory/factories@2018-06-01' = {
  name: '${namePrefix}-adf-${suffix}'
  location: location
  tags: tags
  identity: { type: 'SystemAssigned' }
  properties: {}
}

// ---------- ML: Azure Machine Learning workspace ----------
resource mlWorkspace 'Microsoft.MachineLearningServices/workspaces@2024-04-01' = {
  name: '${namePrefix}-ml-${suffix}'
  location: location
  tags: tags
  identity: { type: 'SystemAssigned' }
  sku: { name: 'Basic', tier: 'Basic' }
  properties: {
    friendlyName: 'ShelfSignal forecasting'
    storageAccount: storage.id
    keyVault: keyVault.id
    applicationInsights: appInsights.id
  }
}

// ---------- GenAI: Azure AI Search (SOP RAG) + Azure OpenAI (agent) ----------
resource aiSearch 'Microsoft.Search/searchServices@2024-03-01-preview' = {
  name: '${namePrefix}-search-${suffix}'
  location: location
  tags: tags
  sku: { name: 'basic' }
  identity: { type: 'SystemAssigned' }
  properties: {
    replicaCount: 1
    partitionCount: 1
    semanticSearch: 'free'
    authOptions: { aadOrApiKey: { aadAuthFailureMode: 'http401WithBearerChallenge' } }
  }
}

resource openAi 'Microsoft.CognitiveServices/accounts@2024-04-01-preview' = {
  name: '${namePrefix}-aoai-${suffix}'
  location: location
  tags: tags
  kind: 'OpenAI'
  sku: { name: 'S0' }
  identity: { type: 'SystemAssigned' }
  properties: {
    customSubDomainName: '${namePrefix}-aoai-${suffix}'
    publicNetworkAccess: 'Enabled' // tighten to private endpoints in prod
    disableLocalAuth: true // Entra ID / managed identity only, no keys
  }
}

resource openAiDeployment 'Microsoft.CognitiveServices/accounts/deployments@2024-04-01-preview' = {
  parent: openAi
  name: openAiDeploymentName
  sku: { name: 'Standard', capacity: 30 }
  properties: {
    model: { format: 'OpenAI', name: 'gpt-4o', version: '2024-08-06' }
  }
}

// ---------- Serving: Container Apps (dashboard/API + approval queue) ----------
resource containerEnv 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: '${namePrefix}-cae-${suffix}'
  location: location
  tags: tags
  properties: {
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: logAnalytics.properties.customerId
        // shared key injected at deploy time via Key Vault reference, not here
        sharedKey: ''
      }
    }
  }
}

resource apiApp 'Microsoft.App/containerApps@2024-03-01' = {
  name: '${namePrefix}-api-${suffix}'
  location: location
  tags: tags
  identity: { type: 'SystemAssigned' }
  properties: {
    managedEnvironmentId: containerEnv.id
    configuration: {
      ingress: { external: true, targetPort: 8765, transport: 'http' }
    }
    template: {
      containers: [
        {
          name: 'shelfsignal-api'
          image: apiImage
          resources: { cpu: json('0.5'), memory: '1Gi' }
          env: [
            { name: 'SHELFSIGNAL_RESULTS', value: '/app/results' }
            { name: 'AZURE_OPENAI_ENDPOINT', value: openAi.properties.endpoint }
            { name: 'AZURE_SEARCH_ENDPOINT', value: 'https://${aiSearch.name}.search.windows.net' }
            { name: 'EVENTHUB_NAMESPACE', value: '${eventHubsNs.name}.servicebus.windows.net' }
            { name: 'LAKE_ACCOUNT', value: storage.name }
          ]
        }
      ]
      scale: { minReplicas: 1, maxReplicas: 3 }
    }
  }
}

// ---------- Governance: Microsoft Purview (lineage/catalogue) ----------
// NOTE: Purview accounts are region-limited and need a separate capacity
// decision; included here so governance is designed-in, deploy may need a
// supported region. Lineage from ADF/Databricks is registered post-deploy.
resource purview 'Microsoft.Purview/accounts@2021-07-01' = {
  name: '${namePrefix}-purview-${suffix}'
  location: location
  tags: tags
  identity: { type: 'SystemAssigned' }
  properties: {}
}

// ---------- Outputs (endpoints only, never keys) ----------
output lakeAccountName string = storage.name
output eventHubNamespace string = eventHubsNs.name
output databricksWorkspace string = databricks.name
output dataFactoryName string = dataFactory.name
output mlWorkspaceName string = mlWorkspace.name
output searchEndpoint string = 'https://${aiSearch.name}.search.windows.net'
output openAiEndpoint string = openAi.properties.endpoint
output apiUrl string = 'https://${apiApp.properties.configuration.ingress.fqdn}'
output keyVaultName string = keyVault.name
