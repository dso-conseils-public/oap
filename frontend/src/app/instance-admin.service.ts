import { HttpClient, HttpParams } from '@angular/common/http';
import { inject, Injectable } from '@angular/core';
import { map } from 'rxjs';
import { IntegrationModel } from './integration-catalog.service';
import { isRecord } from './inventory.service';

export interface InstanceRow {
  account_key: string;
  name: string;
  values: Record<string, string>;
  alerts: string[];
  status_message?: string;
}

export interface InstanceFormDefaults {
  values: Record<string, string>;
  managed_fields: string[];
}

export interface PackageSettings {
  revision: number;
  values: Record<string, number>;
}

export interface CollectionRunSummary {
  status: 'RUNNING' | 'SUCCESS' | 'PARTIAL' | 'FAILED' | 'ABANDONED';
  mode: string;
  started_at: string;
  finished_at: string | null;
  error_type: string | null;
  unavailable_deleted_parents: number;
  recovered_from_deleted_parents: number;
  missing_children: number;
  http_requests?: number;
  list_pages?: number;
  detail_requests?: number;
  http_errors?: number;
  duration_ms?: number;
}

export interface ApiCallWindow {
  day: number;
  week: number;
}

export interface CollectionImportStatus {
  import_key: string;
  name: string;
  method: string;
  path: string;
  object_type: string;
  state: 'active' | 'suspended';
  executable: boolean;
  latest: CollectionRunSummary | null;
  last_success: CollectionRunSummary | null;
  pending: Record<string, number>;
  alerts: ('never_collected' | 'failed' | 'partial' | 'interrupted' | 'stale' | 'pending_children' | 'invalid_schedule')[];
  api_calls?: ApiCallWindow;
}

export interface CollectionStatus {
  imports: CollectionImportStatus[];
  pending: Record<string, number>;
  pending_alert_enabled: boolean;
}

function counts(value: unknown): value is Record<string, number> {
  return isRecord(value) && Object.values(value).every(count);
}

function run(value: unknown): value is CollectionRunSummary | null {
  if (value === null) return true;
  return isRecord(value) && typeof value['status'] === 'string' &&
    ['RUNNING', 'SUCCESS', 'PARTIAL', 'FAILED', 'ABANDONED'].includes(value['status']) &&
    typeof value['mode'] === 'string' && typeof value['started_at'] === 'string' &&
    !Number.isNaN(Date.parse(value['started_at'])) &&
    (value['finished_at'] === null || (typeof value['finished_at'] === 'string' &&
      !Number.isNaN(Date.parse(value['finished_at'])))) &&
    (value['error_type'] === null || typeof value['error_type'] === 'string') &&
    count(value['unavailable_deleted_parents']) && count(value['recovered_from_deleted_parents']) &&
    count(value['missing_children']) &&
    ['http_requests', 'list_pages', 'detail_requests', 'http_errors', 'duration_ms']
      .every(name => value[name] === undefined || count(value[name]));
}

function count(value: unknown): boolean {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0;
}

function apiCalls(value: unknown): boolean {
  return value === undefined || (isRecord(value) && count(value['day']) && count(value['week']));
}

function collectionStatus(value: unknown): CollectionStatus {
  if (!isRecord(value) || !counts(value['pending']) || typeof value['pending_alert_enabled'] !== 'boolean' ||
      !Array.isArray(value['imports']) ||
      !value['imports'].every((item: unknown): item is CollectionImportStatus =>
        isRecord(item) && typeof item['import_key'] === 'string' && typeof item['name'] === 'string' &&
        typeof item['method'] === 'string' && typeof item['path'] === 'string' &&
        typeof item['object_type'] === 'string' && typeof item['executable'] === 'boolean' &&
        (item['state'] === 'active' || item['state'] === 'suspended') &&
        run(item['latest']) && run(item['last_success']) && counts(item['pending']) && apiCalls(item['api_calls']) &&
        Array.isArray(item['alerts']) && item['alerts'].every((alert: unknown) =>
          typeof alert === 'string' &&
          ['never_collected', 'failed', 'partial', 'interrupted', 'stale', 'pending_children', 'invalid_schedule'].includes(alert)))) {
    throw new Error('Réponse de l’état des collectes invalide.');
  }
  return { imports: value['imports'], pending: value['pending'], pending_alert_enabled: value['pending_alert_enabled'] };
}

function row(model: IntegrationModel, raw: unknown): InstanceRow {
  if (!isRecord(raw) || typeof raw['account_key'] !== 'string' || typeof raw['name'] !== 'string') {
    throw new Error('Réponse de l’API des instances invalide.');
  }
  const values: Record<string, string> = {};
  for (const field of model.instance_fields ?? []) {
    if (field.type === 'password') continue;
    const value = raw[field.name];
    if (typeof value !== 'string') throw new Error('Champ d’instance absent de la réponse.');
    values[field.name] = value;
  }
  const alerts = raw['alerts'] ?? [];
  if (!Array.isArray(alerts) || !alerts.every((item: unknown) => typeof item === 'string')) {
    throw new Error('Alertes d’instance invalides.');
  }
  const status = raw['status_message'];
  if (status !== undefined && typeof status !== 'string') throw new Error('État d’instance invalide.');
  return { account_key: raw['account_key'], name: raw['name'], values, alerts, status_message: status };
}

function packageSettings(model: IntegrationModel, raw: unknown): PackageSettings {
  if (!isRecord(raw) || typeof raw['revision'] !== 'number' || !count(raw['revision']) ||
      !isRecord(raw['values'])) {
    throw new Error('Configuration du package invalide.');
  }
  const values = raw['values'];
  if (Object.keys(values).length !== (model.settings_fields?.length ?? 0) ||
      !model.settings_fields?.every(field => {
        const value = values[field.name];
        return typeof value === 'number' && Number.isSafeInteger(value) &&
          value >= field.minimum && value <= field.maximum;
      })) {
    throw new Error('Configuration du package invalide.');
  }
  const parsed: Record<string, number> = {};
  for (const field of model.settings_fields ?? []) {
    const value = values[field.name];
    if (typeof value !== 'number') throw new Error('Configuration du package invalide.');
    parsed[field.name] = value;
  }
  return { revision: raw['revision'], values: parsed };
}

@Injectable({ providedIn: 'root' })
export class InstanceAdminService {
  private readonly http = inject(HttpClient);
  private url(model: IntegrationModel) { return `/cred/integrations/${encodeURIComponent(model.id)}`; }

  defaults(model: IntegrationModel, id: string | null) {
    const url = `${this.url(model)}/defaults${id === null ? '' : `?instance_id=${encodeURIComponent(id)}`}`;
    return this.http.get<unknown>(url).pipe(map(raw => {
      const fields = model.instance_fields ?? [];
      if (!isRecord(raw) || !isRecord(raw['values']) || !Array.isArray(raw['managed_fields']) ||
          !Object.entries(raw['values']).every(([key, value]) =>
            typeof value === 'string' && fields.some(field => field.name === key && field.type !== 'password')) ||
          !raw['managed_fields'].every((key: unknown): key is string =>
            typeof key === 'string' && fields.some(field => field.name === key))) {
        throw new Error('Valeurs initiales du formulaire invalides.');
      }
      const values: Record<string, string> = {};
      for (const [key, value] of Object.entries(raw['values'])) {
        if (typeof value !== 'string') throw new Error('Valeur initiale invalide.');
        values[key] = value;
      }
      return { values, managed_fields: raw['managed_fields'] } satisfies InstanceFormDefaults;
    }));
  }

  list(model: IntegrationModel) {
    return this.http.get<unknown>(this.url(model)).pipe(map(raw => {
      if (!Array.isArray(raw)) throw new Error('Liste des instances invalide.');
      return raw.map(item => row(model, item));
    }));
  }

  collection(model: IntegrationModel, id: string) {
    return this.http.get<unknown>(
      `/integrations/models/${encodeURIComponent(model.id)}/instances/${encodeURIComponent(id)}/collection`,
    ).pipe(map(collectionStatus));
  }

  test(model: IntegrationModel, form: Record<string, string>) {
    return this.http.post<unknown>(`${this.url(model)}/test`, form).pipe(map(raw => {
      if (!isRecord(raw) || typeof raw['account_key'] !== 'string' || !raw['account_key']) {
        throw new Error('Identifiant source absent de la réponse.');
      }
      return raw['account_key'];
    }));
  }

  testSaved(model: IntegrationModel, id: string) {
    return this.http.post(`${this.url(model)}/${encodeURIComponent(id)}/test`, {});
  }

  settings(model: IntegrationModel) {
    return this.http.get<unknown>(`${this.url(model)}/settings`).pipe(map(raw => packageSettings(model, raw)));
  }

  saveSettings(model: IntegrationModel, settings: PackageSettings) {
    return this.http.put<unknown>(`${this.url(model)}/settings`, settings).pipe(map(raw => packageSettings(model, raw)));
  }

  save(model: IntegrationModel, form: Record<string, string>, id: string | null) {
    const url = this.url(model);
    const response = id === null ? this.http.post<unknown>(url, form)
      : this.http.put<unknown>(`${url}/${encodeURIComponent(id)}`, form);
    return response.pipe(map(raw => row(model, raw)));
  }

  delete(model: IntegrationModel, id: string, purge = false) {
    const params = purge ? new HttpParams().set('purge', 'true') : undefined;
    return this.http.delete(`${this.url(model)}/${encodeURIComponent(id)}`, { params });
  }
}
