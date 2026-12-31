import { HttpClient } from '@angular/common/http';
import { inject, Injectable } from '@angular/core';
import { map } from 'rxjs';
import { isRecord } from './inventory.service';

export interface CollectionAlertConfig {
  revision: number;
  missed_occurrences: number;
  never_collected: boolean;
  failed: boolean;
  partial: boolean;
  interrupted: boolean;
  stale: boolean;
  pending_children: boolean;
}

function parse(value: unknown): CollectionAlertConfig {
  if (!isRecord(value) || typeof value['revision'] !== 'number' ||
      !Number.isSafeInteger(value['revision']) || value['revision'] < 0 ||
      typeof value['missed_occurrences'] !== 'number' || !Number.isInteger(value['missed_occurrences']) ||
      value['missed_occurrences'] < 1 || value['missed_occurrences'] > 100 ||
      typeof value['never_collected'] !== 'boolean' || typeof value['failed'] !== 'boolean' ||
      typeof value['partial'] !== 'boolean' ||
      typeof value['interrupted'] !== 'boolean' || typeof value['stale'] !== 'boolean' ||
      typeof value['pending_children'] !== 'boolean') {
    throw new Error('Configuration des alertes invalide.');
  }
  return {
    revision: value['revision'], missed_occurrences: value['missed_occurrences'],
    never_collected: value['never_collected'], failed: value['failed'], partial: value['partial'],
    interrupted: value['interrupted'], stale: value['stale'], pending_children: value['pending_children'],
  };
}

@Injectable({ providedIn: 'root' })
export class CollectionAlertsService {
  private readonly http = inject(HttpClient);
  private readonly url = '/integrations/collection-alerts';

  get() { return this.http.get<unknown>(this.url).pipe(map(parse)); }
  save(config: CollectionAlertConfig) { return this.http.put<unknown>(this.url, config).pipe(map(parse)); }
}
