import { HttpClient } from '@angular/common/http';
import { inject, Injectable } from '@angular/core';
import { map } from 'rxjs';
import { isRecord } from './inventory.service';

export interface ApiCallTotals {
  calls: number;
  errors: number;
  duration_ms: number;
  response_bytes: number;
}

export interface ApiCallEndpoint extends ApiCallTotals {
  host: string;
  integration: string;
  service: string;
  method: string;
  endpoint: string;
  origin: string;
  statuses: Record<string, number>;
}

export interface ApiCallImport extends ApiCallTotals {
  instance_id: string;
  import_key: string;
  import_name: string | null;
  path: string | null;
  instance_name: string | null;
}

export interface ApiCallReport {
  hours: number;
  since: string;
  bucket: 'hour' | 'day';
  generated_at: string;
  total: ApiCallTotals;
  hosts: { host: string; instances: string[] }[];
  integrations: string[];
  endpoints: ApiCallEndpoint[];
  imports: ApiCallImport[];
  timeline: { start: string; calls: number; errors: number }[];
}

function count(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0;
}

function text(value: unknown): value is string {
  return typeof value === 'string';
}

function optionalText(value: unknown): value is string | null {
  return value === null || text(value);
}

function date(value: unknown): value is string {
  return text(value) && !Number.isNaN(Date.parse(value));
}

function totals(value: unknown): value is ApiCallTotals {
  return isRecord(value) && count(value['calls']) && count(value['errors']) &&
    count(value['duration_ms']) && count(value['response_bytes']);
}

function endpoint(value: unknown): value is ApiCallEndpoint {
  return totals(value) && isRecord(value) &&
    ['host', 'integration', 'service', 'method', 'endpoint', 'origin'].every(name => text(value[name])) &&
    isRecord(value['statuses']) && Object.values(value['statuses']).every(count);
}

function importRow(value: unknown): value is ApiCallImport {
  return totals(value) && isRecord(value) && text(value['instance_id']) && text(value['import_key']) &&
    optionalText(value['import_name']) && optionalText(value['path']) && optionalText(value['instance_name']);
}

function parse(value: unknown): ApiCallReport {
  if (!isRecord(value) || !count(value['hours']) || !date(value['since']) ||
      !['hour', 'day'].includes(value['bucket'] as string) ||
      !date(value['generated_at']) || !totals(value['total']) ||
      !Array.isArray(value['hosts']) || !value['hosts'].every(item =>
        isRecord(item) && text(item['host']) && Array.isArray(item['instances']) && item['instances'].every(text)) ||
      !Array.isArray(value['integrations']) || !value['integrations'].every(text) ||
      !Array.isArray(value['endpoints']) || !value['endpoints'].every(endpoint) ||
      !Array.isArray(value['imports']) || !value['imports'].every(importRow) ||
      !Array.isArray(value['timeline']) || !value['timeline'].every(item =>
        isRecord(item) && date(item['start']) && count(item['calls']) && count(item['errors']))) {
    throw new Error('Réponse des appels sortants invalide.');
  }
  return {
    hours: value['hours'], since: value['since'], bucket: value['bucket'] as 'hour' | 'day',
    generated_at: value['generated_at'],
    total: value['total'], hosts: value['hosts'], integrations: value['integrations'],
    endpoints: value['endpoints'], imports: value['imports'],
    timeline: value['timeline'],
  };
}

@Injectable({ providedIn: 'root' })
export class ApiCallsService {
  private readonly http = inject(HttpClient);

  report(hours: number, integration: string) {
    const params: Record<string, string | number> = { hours };
    if (integration) params['integration'] = integration;
    return this.http.get<unknown>('/integrations/api-calls', { params }).pipe(map(parse));
  }
}
