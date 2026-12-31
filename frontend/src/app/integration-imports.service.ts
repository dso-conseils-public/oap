import { HttpClient } from '@angular/common/http';
import { inject, Injectable } from '@angular/core';
import { map, Observable } from 'rxjs';

export type ImportMethod = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';
const methods: readonly string[] = ['GET', 'POST', 'PUT', 'PATCH', 'DELETE'];

export interface ImportVariant {
  name: string;
  query: Record<string, string>;
  deleted: boolean | null;
}

export interface ImportSource {
  path: string;
  items_path: string;
  id_field: string;
  pagination: 'none' | 'page_size' | 'top_skip' | 'start_index';
  count_parameter?: boolean;
  require_total?: boolean;
  verify_first_page?: boolean;
  variants: ImportVariant[];
  pre_process: string[];
}

export interface ImportDetail {
  path: string;
  id_field: string;
}

export interface ImportParent extends ImportSource {
  field: string;
  where?: Record<string, string>;
  detail?: ImportDetail | null;
  link_field?: string;
  child_document?: boolean;
  skip_missing_child?: boolean;
}

interface UpdateLimits {
  qualification: 'mock_only' | 'source_verified';
  max_window_seconds: number;
  overlap_seconds: number;
  settle_seconds: number;
  max_gap_seconds: number;
  max_requests: number;
  max_run_seconds: number;
  max_objects: number;
  dependents: string[];
}

interface UpdateDateField { source_field: string; query_parameter: string }
type UpdatePolicy = UpdateLimits & (
  { strategy: 'time_windows'; created: UpdateDateField; modified: UpdateDateField } |
  { strategy: 'ordered'; date: UpdateDateField }
);

export interface ImportDefinition extends ImportSource {
  name: string;
  method: ImportMethod;
  schedule: string;
  object_type: string;
  custom_object_type?: boolean;
  version_field: string;
  post_process: string[];
  detail?: ImportDetail | null;
  parent?: ImportParent | null;
  update?: UpdatePolicy | null;
  parent_delta?: boolean;
}

export interface OpenApiOperation {
  name: string;
  method: ImportMethod;
  path: string;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function operation(value: unknown): OpenApiOperation {
  if (
    !isRecord(value) || typeof value['name'] !== 'string'
    || typeof value['path'] !== 'string' || typeof value['method'] !== 'string'
    || !methods.includes(value['method'])
  ) throw new Error('Réponse de configuration invalide.');
  return { name: value['name'], path: value['path'], method: value['method'] as ImportMethod };
}

export function importDefinition(item: unknown): ImportDefinition {
  const base = operation(item);
  if (!isRecord(item) || typeof item['schedule'] !== 'string'
    || typeof item['items_path'] !== 'string' || typeof item['id_field'] !== 'string') {
    throw new Error('Réponse de configuration invalide.');
  }
  const objectType = item['object_type'] ?? '';
  const customObjectType = item['custom_object_type'] ?? false;
  const versionField = item['version_field'] ?? '';
  const pagination = item['pagination'] ?? 'none';
  const countParameter = item['count_parameter'] ?? true;
  const requireTotal = item['require_total'] ?? false;
  const verifyFirstPage = item['verify_first_page'] ?? false;
  const variants = item['variants'] ?? [];
  const preProcess = item['pre_process'] ?? [];
  const postProcess = item['post_process'] ?? [];
  const detail = item['detail'] ?? null;
  const parent = item['parent'] ?? null;
  const parentDelta = item['parent_delta'] ?? false;
  const update = item['update'] ?? null;
  if (typeof objectType !== 'string' || typeof customObjectType !== 'boolean'
    || typeof versionField !== 'string' || !isPagination(pagination)
    || typeof countParameter !== 'boolean' || typeof requireTotal !== 'boolean'
    || typeof verifyFirstPage !== 'boolean'
    || !isImportVariants(variants) || !Array.isArray(preProcess)
    || !preProcess.every((name: unknown) => typeof name === 'string') || !Array.isArray(postProcess)
    || !postProcess.every((name: unknown) => typeof name === 'string')
    || !isImportDetail(detail) || !isImportParent(parent) || typeof parentDelta !== 'boolean' || !isUpdatePolicy(update)) {
    throw new Error('Réponse de configuration invalide.');
  }
  return { ...base, schedule: item['schedule'], items_path: item['items_path'], id_field: item['id_field'],
    object_type: objectType, custom_object_type: customObjectType, version_field: versionField,
    pagination, count_parameter: countParameter,
    require_total: requireTotal, verify_first_page: verifyFirstPage, variants, pre_process: preProcess,
    post_process: postProcess, detail, parent, parent_delta: parentDelta, update };
}

function isPagination(value: unknown): value is ImportSource['pagination'] {
  return value === 'none' || value === 'page_size' || value === 'top_skip' || value === 'start_index';
}

export function isImportDetail(value: unknown): value is ImportDetail | null {
  return value === null || (isRecord(value) && typeof value['path'] === 'string'
    && typeof value['id_field'] === 'string');
}

export function isImportParent(value: unknown): value is ImportParent | null {
  return value === null || (isRecord(value) && typeof value['path'] === 'string'
    && typeof value['items_path'] === 'string' && typeof value['id_field'] === 'string'
    && typeof value['field'] === 'string' && isPagination(value['pagination'])
    && (value['count_parameter'] === undefined || typeof value['count_parameter'] === 'boolean')
    && (value['require_total'] === undefined || typeof value['require_total'] === 'boolean')
    && (value['verify_first_page'] === undefined || typeof value['verify_first_page'] === 'boolean')
    && isImportVariants(value['variants']) && Array.isArray(value['pre_process'])
    && value['pre_process'].every((name: unknown) => typeof name === 'string'));
}

export function isImportVariants(value: unknown): value is ImportVariant[] {
  return Array.isArray(value) && value.every(item =>
    isRecord(item) && typeof item['name'] === 'string' && isRecord(item['query'])
    && Object.values(item['query']).every(value => typeof value === 'string')
    && (item['deleted'] === null || typeof item['deleted'] === 'boolean'));
}

export function isUpdatePolicy(value: unknown): value is UpdatePolicy | null {
  if (value === null) return true;
  if (!isRecord(value)
    || (value['qualification'] !== 'mock_only' && value['qualification'] !== 'source_verified')) {
    return false;
  }
  const dateField = (field: unknown) => isRecord(field)
    && typeof field['source_field'] === 'string' && typeof field['query_parameter'] === 'string';
  return ((value['strategy'] === 'time_windows' && dateField(value['created']) && dateField(value['modified'])) ||
      (value['strategy'] === 'ordered' && dateField(value['date'])))
    && ['max_window_seconds', 'overlap_seconds', 'settle_seconds', 'max_gap_seconds',
      'max_requests', 'max_run_seconds', 'max_objects'].every(key =>
      typeof value[key] === 'number' && Number.isInteger(value[key]))
    && Array.isArray(value['dependents']) && value['dependents'].every(item => typeof item === 'string');
}

@Injectable({ providedIn: 'root' })
export class IntegrationImportsService {
  private readonly http = inject(HttpClient);

  private url(model: string): string {
    return `/integrations/models/${encodeURIComponent(model)}`;
  }

  inspectOpenApi(model: string, file: File): Observable<OpenApiOperation[]> {
    const body = new FormData();
    body.append('file', file);
    return this.http.post<unknown>(`${this.url(model)}/openapi`, body).pipe(map(response => {
      if (!Array.isArray(response)) throw new Error('Réponse OpenAPI invalide.');
      return response.map(operation);
    }));
  }
}
