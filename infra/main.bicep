// Azure Database for PostgreSQL Flexible Server, smallest burstable tier.
// Typical cost: about $13/month if left running. Run `azd down` when finished.
param location string = resourceGroup().location
param serverName string = 'pg${uniqueString(resourceGroup().id)}'
@secure()
param adminPassword string

resource pg 'Microsoft.DBforPostgreSQL/flexibleServers@2024-08-01' = {
  name: serverName
  location: location
  sku: { name: 'Standard_B1ms', tier: 'Burstable' }
  properties: {
    version: '16'
    administratorLogin: 'pgadmin'
    administratorLoginPassword: adminPassword
    storage: { storageSizeGB: 32 }
    backup: { backupRetentionDays: 7, geoRedundantBackup: 'Disabled' }
    highAvailability: { mode: 'Disabled' }
  }
}

resource extensions 'Microsoft.DBforPostgreSQL/flexibleServers/configurations@2024-08-01' = {
  parent: pg
  name: 'azure.extensions'
  properties: { value: 'HYPOPG,VECTOR,PG_STAT_STATEMENTS', source: 'user-override' }
}

output host string = pg.properties.fullyQualifiedDomainName
