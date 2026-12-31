import { HttpClient } from '@angular/common/http';
import { inject, Injectable } from '@angular/core';
import { map, Observable } from 'rxjs';
import { ImportDefinition, importDefinition } from './integration-imports.service';
import { isRecord } from './inventory.service';

export type InstanceImportState = 'active' | 'suspended';

export interface ImportInstance {
  account_key: string;
  name: string;
}

export interface InstanceImport {
  id: number;
  position: number;
  manifest_ref: string | null;
  state: InstanceImportState;
  revision: number;
  definition: ImportDefinition;
}

function instance(value: unknown): ImportInstance {
  if (!isRecord(value) || typeof value['account_key'] !== 'string' || typeof value['name'] !== 'string') {
    throw new Error('Réponse de l’API des instances invalide.');
  }
  return { account_key: value['account_key'], name: value['name'] };
}

function instanceImport(value: unknown): InstanceImport {
  if (!isRecord(value) || typeof value['id'] !== 'number' || !Number.isSafeInteger(value['id'])
    || typeof value['position'] !== 'number' || !Number.isSafeInteger(value['position'])
    || !(value['manifest_ref'] === null || typeof value['manifest_ref'] === 'string')
    || (value['state'] !== 'active' && value['state'] !== 'suspended')
    || typeof value['revision'] !== 'number' || !Number.isSafeInteger(value['revision'])) {
    throw new Error('Réponse des imports de l’instance invalide.');
  }
  return {
    id: value['id'], position: value['position'], manifest_ref: value['manifest_ref'],
    state: value['state'], revision: value['revision'], definition: importDefinition(value['definition']),
  };
}

@Injectable({ providedIn: 'root' })
export class InstanceImportsService {
  private readonly http = inject(HttpClient);

  instances(model: string): Observable<ImportInstance[]> {
    return this.http.get<unknown>(`/cred/integrations/${encodeURIComponent(model)}`).pipe(map(raw => {
      if (!Array.isArray(raw)) throw new Error('Liste des instances invalide.');
      return raw.map(instance);
    }));
  }

  list(model: string, instanceId: string): Observable<InstanceImport[]> {
    return this.http.get<unknown>(this.importsUrl(model, instanceId)).pipe(map(raw => {
      if (!Array.isArray(raw)) throw new Error('Réponse des imports de l’instance invalide.');
      return raw.map(instanceImport);
    }));
  }

  setState(model: string, instanceId: string, item: InstanceImport, state: InstanceImportState): Observable<InstanceImport> {
    return this.http.put<unknown>(`${this.importsUrl(model, instanceId)}/${item.id}/state`, { state, revision: item.revision })
      .pipe(map(instanceImport));
  }

  replace(model: string, instanceId: string, item: InstanceImport, definition: ImportDefinition): Observable<InstanceImport> {
    return this.http.put<unknown>(`${this.importsUrl(model, instanceId)}/${item.id}`, { revision: item.revision, definition })
      .pipe(map(instanceImport));
  }

  add(model: string, instanceId: string, definition: ImportDefinition): Observable<InstanceImport> {
    return this.http.post<unknown>(this.importsUrl(model, instanceId), { definition }).pipe(map(instanceImport));
  }

  remove(model: string, instanceId: string, item: InstanceImport, purge = false): Observable<void> {
    const purgeParam = purge ? '&purge=true' : '';
    return this.http.delete<unknown>(`${this.importsUrl(model, instanceId)}/${item.id}?revision=${item.revision}${purgeParam}`)
      .pipe(map(() => undefined));
  }

  private importsUrl(model: string, instanceId: string): string {
    return `/integrations/models/${encodeURIComponent(model)}/instances/${encodeURIComponent(instanceId)}/imports`;
  }
}
