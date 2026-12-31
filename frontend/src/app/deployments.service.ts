import { inject, Injectable } from '@angular/core';
import { map, Observable } from 'rxjs';
import {
  InventoryColumn, InventoryDocument, InventoryRequest, InventoryService, InventoryTarget, isRecord,
} from './inventory.service';

export interface Deployment extends InventoryDocument {
  name: string;
}

export interface DeploymentPage {
  data: Deployment[];
  total: number;
}

export interface DeploymentFilters {
  environment: string;
  status: string;
  deleted: string;
  createdFrom: string;
  createdTo: string;
}

export interface FilterOptions {
  tenant: string;
  environments: { org_id: string; environment: string }[];
  statuses: { status: string }[];
}

export interface DeploymentSchema {
  columns: InventoryColumn[];
  storageMode?: 'jsonb';
}

const target: InventoryTarget = { integration: 'vra', type: 'deployment' };
const legacyColumns: InventoryColumn[] = [
  'id', 'orgId', 'name', 'project', 'ownedBy', 'blueprint', 'status', 'description',
  'createdBy', 'lastUpdatedBy', 'createdAt', 'lastUpdatedAt', 'leaseExpireAt', 'row_updated_at', 'deleted',
].map(column_name => ({ column_name, data_type: 'text' }));

function isDeployment(row: InventoryDocument): row is Deployment {
  const optionalString = (value: unknown) => value == null || typeof value === 'string';
  const namedObject = (value: unknown) => value == null || (isRecord(value) && optionalString(value['name']));
  return typeof row['name'] === 'string' && optionalString(row['ownedBy']) && optionalString(row['createdAt']) &&
    optionalString(row['status']) && namedObject(row['project']) && namedObject(row['blueprint']) &&
    (row['deleted'] == null || typeof row['deleted'] === 'boolean');
}

/** Adapter for the dedicated vRA deployment search; inventory pages use InventoryService directly. */
@Injectable({ providedIn: 'root' })
export class DeploymentsService {
  private readonly inventory = inject(InventoryService);

  getPage(
    request: InventoryRequest, selection?: DeploymentFilters, schema?: DeploymentSchema, exportAll = false,
  ): Observable<DeploymentPage> {
    return this.inventory.getPage(target, request, schema?.columns ?? legacyColumns, selection ? {
      instance: selection.environment === 'all' ? '' : selection.environment,
      deleted: selection.deleted, createdFrom: selection.createdFrom, createdTo: selection.createdTo,
      values: { status: selection.status },
    } : undefined, exportAll).pipe(map(page => {
      if (!page.data.every(isDeployment)) throw new Error('Invalid deployments response');
      return { data: page.data, total: page.total };
    }));
  }

  getFilterOptions(): Observable<FilterOptions> {
    return this.inventory.getFilterOptions(target).pipe(map(options => ({
      tenant: options.tenant,
      environments: options.instances.map(item => ({ org_id: item.id, environment: item.name })),
      statuses: (options.values['status'] ?? []).map(status => ({ status })),
    })));
  }

  getColumns(): Observable<DeploymentSchema> {
    return this.inventory.getColumns(target).pipe(map(schema => ({
      columns: schema.columns, ...(schema.storageMode ? { storageMode: schema.storageMode } : {}),
    })));
  }

  getDocument(id: string, instance?: string): Observable<Deployment> {
    return this.inventory.getDocument(target, id, instance).pipe(map(document => {
      if (!isDeployment(document)) throw new Error('Invalid deployment document');
      return document;
    }));
  }
}
