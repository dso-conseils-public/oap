import { HttpClient, HttpErrorResponse, HttpParams } from '@angular/common/http';
import { inject, Injectable } from '@angular/core';
import { IGetRowsParams } from 'ag-grid-community';
import { catchError, map, Observable } from 'rxjs';

export interface InventoryTarget {
  integration: string;
  type: string;
}

export interface InventoryDocument extends Record<string, unknown> {
  id: string;
}

export interface InventoryColumn {
  column_name: string;
  data_type: string;
}

export interface InventorySchema {
  tenant: string;
  columns: InventoryColumn[];
  storageMode?: 'jsonb';
}

export type InventoryDateKind = 'created' | 'updated' | 'deleted' | '';

export interface InventoryFilters {
  instance: string;
  deleted: string;
  createdFrom: string;
  createdTo: string;
  dateKind?: InventoryDateKind;
  dateFrom?: string;
  dateTo?: string;
  values: Record<string, string>;
}

export interface InventoryOptions {
  tenant: string;
  instances: { id: string; name: string; last_collection?: string | null }[];
  values: Partial<Record<string, string[]>>;
}

export interface InventoryResult {
  data: InventoryDocument[];
  total: number;
}

export interface InventoryRelated {
  data: InventoryDocument;
  relations: Partial<Record<string, InventoryDocument[]>>;
}

export type InventoryRequest = Pick<IGetRowsParams, 'startRow' | 'endRow' | 'sortModel' | 'filterModel'>;
const filterTypes = new Set(['contains', 'startsWith', 'endsWith', 'equals']);

export interface ColumnFilter {
  field: string;
  type: string;
  filter: string;
}
export type FilterItem = ColumnFilter | { or: ColumnFilter[] };


const API_ERROR_MESSAGES: Record<string, string> = {
  'Invalid filter or sort': 'Filtre ou tri invalide : vérifiez les critères saisis.',
  'Invalid sort': 'Tri invalide : colonne de tri inconnue ou non triable.',
  'Invalid column filter': 'Filtre invalide : champ ou valeur non reconnu.',
  'Invalid filter column': 'Ce champ ne peut pas être filtré (objet ou champ non interrogeable).',
  'Invalid filter operation': 'Opération de filtre non supportée.',
  'Invalid filter group': 'Groupe de filtres invalide.',
  'Invalid date range': 'Plage de dates invalide : la date de début doit précéder la date de fin.',
  'Date bounds must include a timezone': 'Les bornes de dates doivent inclure un fuseau horaire.',
  'Cannot combine legacy and timestamp date filters': 'Les filtres de dates anciennes et nouvelles ne sont pas combinables.',
  'A date kind is required': 'Choisissez un type de date (créé, mis à jour ou supprimé).',
  'No date of this kind for this object type': 'Ce type d’objet ne fournit pas ce type de date.',
  'Deletion dates require deleted objects': 'Les dates de suppression nécessitent de filtrer sur les objets supprimés.',
  'No creation date for this object type': 'Ce type d’objet ne fournit pas de date de création.',
  'Invalid creation date range': 'Plage de dates de création invalide.',
  'Integration identifier required for this object': 'Plusieurs instances peuvent contenir cet identifiant : précisez l’instance.',
  'Object not found': 'Objet introuvable dans cet inventaire.',
  'Unknown object type': 'Type d’inventaire inconnu.',
  'Invalid inventory document': 'Document d’inventaire invalide.',
  'Invalid inventory object': 'Objet d’inventaire invalide.',
  'Invalid related object': 'Objet lié invalide.',
  'Unable to count inventory': 'Impossible de compter les objets.',
};

/** Traduit les erreurs API connues en message utilisateur ; fallback sinon. */
export function friendlyApiError(error: unknown, fallback: string): string {
  if (error instanceof HttpErrorResponse && typeof error.error?.detail === 'string') {
    return API_ERROR_MESSAGES[error.error.detail] ?? fallback;
  }
  return fallback;
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isDocument(value: unknown): value is InventoryDocument {
  return isRecord(value) && typeof value['id'] === 'string' && value['id'].length > 0;
}

export function isJsonColumn(column: InventoryColumn): boolean {
  return column.data_type === 'json' || column.data_type === 'jsonb';
}

function documentResponse(response: unknown, id: string, instance?: string): InventoryDocument {
  if (!isRecord(response) || !isDocument(response['data']) || response['data'].id !== id ||
      (instance && response['data']['instance_id'] !== instance)) {
    throw new Error('Document d’inventaire invalide.');
  }
  return response['data'];
}

@Injectable({ providedIn: 'root' })
export class InventoryService {
  private readonly http = inject(HttpClient);

  private url(target: InventoryTarget): string {
    return `/inventory/${encodeURIComponent(target.integration)}/${encodeURIComponent(target.type)}`;
  }

  getColumns(target: InventoryTarget): Observable<InventorySchema> {
    return this.http.get<unknown>(`${this.url(target)}/columns`).pipe(map(response => {
      if (!isRecord(response) || typeof response['tenant'] !== 'string' || !response['tenant'] ||
          !Array.isArray(response['columns']) || !response['columns'].length ||
          !response['columns'].every((item: unknown): item is InventoryColumn =>
            isRecord(item) && typeof item['column_name'] === 'string' && !!item['column_name'] &&
            typeof item['data_type'] === 'string' && !!item['data_type']) ||
          new Set(response['columns'].map(item => item.column_name)).size !== response['columns'].length ||
          (response['storage_mode'] !== undefined && response['storage_mode'] !== 'jsonb')) {
        throw new Error('Colonnes d’inventaire invalides.');
      }
      return {
        tenant: response['tenant'], columns: response['columns'],
        ...(response['storage_mode'] === 'jsonb' ? { storageMode: 'jsonb' as const } : {}),
      };
    }));
  }

  getFilterOptions(target: InventoryTarget): Observable<InventoryOptions> {
    return this.http.get<unknown>(`${this.url(target)}/filter-options`).pipe(map(response => {
      if (!isRecord(response) || typeof response['tenant'] !== 'string' || !response['tenant'] ||
          !Array.isArray(response['instances']) ||
          !response['instances'].every((item: unknown): item is { id: string; name: string; last_collection?: string | null } =>
            isRecord(item) && typeof item['id'] === 'string' && typeof item['name'] === 'string' &&
            (item['last_collection'] === undefined || item['last_collection'] === null || typeof item['last_collection'] === 'string')) ||
          !isRecord(response['values'])) {
        throw new Error('Options d’inventaire invalides.');
      }
      const entries = Object.entries(response['values']).map(([field, values]): [string, string[]] => {
        if (!Array.isArray(values) || !values.every((value: unknown) => typeof value === 'string')) {
          throw new Error('Valeurs de filtre invalides.');
        }
        return [field, values];
      });
      return { tenant: response['tenant'], instances: response['instances'], values: Object.fromEntries(entries) };
    }));
  }

  getPage(
    target: InventoryTarget, request: InventoryRequest, columns: InventoryColumn[],
    selection?: InventoryFilters, exportAll = false,
  ): Observable<InventoryResult> {
    const pageSize = request.endRow - request.startRow;
    let params = new HttpParams().set('page', exportAll || pageSize <= 0 ? 1 : request.startRow / pageSize + 1)
      .set('page_size', exportAll ? -1 : pageSize);
    if (exportAll) params = params.set('full_documents', true);
    const scalar = new Set(columns.filter(column => !isJsonColumn(column)).map(column => column.column_name));
    const sort = request.sortModel[0];
    if (sort && scalar.has(sort.colId) && (sort.sort === 'asc' || sort.sort === 'desc')) {
      params = params.set('order_by', JSON.stringify({ column: sort.colId, dir: sort.sort }));
    }
    const filters: FilterItem[] = [];
    if (isRecord(request.filterModel)) {
      for (const [field, value] of Object.entries(request.filterModel)) {
        if (scalar.has(field) && isRecord(value) && typeof value['filter'] === 'string' &&
            typeof value['type'] === 'string' && filterTypes.has(value['type'])) {
          filters.push({ field, type: value['type'], filter: value['filter'] });
        }
      }
    }
    for (const [field, value] of Object.entries(selection?.values ?? {})) {
      if (value && scalar.has(field)) filters.push({ field, type: 'equals', filter: value });
    }
    if (filters.length) params = params.set('filters', JSON.stringify(filters));
    if (selection?.instance) params = params.set('instance', selection.instance);
    if (selection?.deleted) params = params.set('deleted', selection.deleted);
    if (selection?.createdFrom) params = params.set('created_from', selection.createdFrom);
    if (selection?.createdTo) params = params.set('created_to', selection.createdTo);
    if (selection?.dateKind) params = params.set('date_kind', selection.dateKind);
    if (selection?.dateFrom) params = params.set('date_from', selection.dateFrom);
    if (selection?.dateTo) params = params.set('date_to', selection.dateTo);
    return this.http.get<unknown>(`${this.url(target)}/objects`, { params }).pipe(map(response => {
      if (!isRecord(response) || !Array.isArray(response['data']) || !response['data'].every(isDocument) ||
          typeof response['total'] !== 'number' || !Number.isSafeInteger(response['total']) || response['total'] < 0) {
        throw new Error('Réponse d’inventaire invalide.');
      }
      return { data: response['data'], total: response['total'] };
    }), catchError(error => {
      throw new Error(friendlyApiError(error, 'Impossible de charger les objets. Vérifiez votre connexion ou reconnectez-vous.'));
    }));
  }

  getDocument(target: InventoryTarget, id: string, instance?: string): Observable<InventoryDocument> {
    const params = instance ? new HttpParams().set('instance', instance) : new HttpParams();
    return this.http.get<unknown>(`${this.url(target)}/objects/${encodeURIComponent(id)}`, { params }).pipe(
      map(response => documentResponse(response, id, instance)),
    );
  }

  getRelated(target: InventoryTarget, id: string, instance?: string): Observable<InventoryRelated> {
    const params = instance ? new HttpParams().set('instance', instance) : new HttpParams();
    return this.http.get<unknown>(`${this.url(target)}/objects/${encodeURIComponent(id)}/related`, { params }).pipe(
      map(response => {
        const data = documentResponse(response, id, instance);
        if (!isRecord(response) || !isRecord(response['relations'])) {
          throw new Error('Relations d’inventaire invalides.');
        }
        const entries = Object.entries(response['relations']).map(([name, rows]): [string, InventoryDocument[]] => {
          if (!Array.isArray(rows) || !rows.every(isDocument) ||
              rows.some(row => row['instance_id'] !== data['instance_id'])) {
            throw new Error('Objets liés invalides.');
          }
          return [name, rows];
        });
        return { data, relations: Object.fromEntries(entries) };
      }),
    );
  }
}
