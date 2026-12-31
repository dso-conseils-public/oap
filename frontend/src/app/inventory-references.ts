import { HttpErrorResponse } from '@angular/common/http';
import { inject, Injectable } from '@angular/core';
import { Observable, catchError, from, map, mergeMap, of, toArray } from 'rxjs';
import { IntegrationModel, ObjectTypeDefinition } from './integration-catalog.service';
import { InventoryService, InventoryTarget } from './inventory.service';
import { InventoryObjectLinks } from './inventory-object-links';

export interface InventoryReferenceChoice {
  label: string;
  value: unknown;
  href: string | null;
}

export function referenceTargets(model: IntegrationModel, source: ObjectTypeDefinition): ReadonlyMap<string, InventoryTarget> {
  const candidates = new Map<string, Set<string>>();
  const add = (field: string, type: string) => {
    const types = candidates.get(field) ?? new Set<string>();
    types.add(type);
    candidates.set(field, types);
  };
  for (const relation of source.relations) add(relation.name, relation.object_type);
  for (const type of model.object_types) {
    for (const relation of type.relations) {
      if (relation.object_type !== source.id) continue;
      const path = relation.field.split('.');
      if (path.length === 1 || (path.length === 2 && path[1] === 'id')) add(path[0], type.id);
    }
  }
  return new Map([...candidates].flatMap(([field, types]) =>
    types.size === 1 ? [[field, { integration: model.id, type: [...types][0] }] as const] : []));
}

@Injectable({ providedIn: 'root' })
export class InventoryReferences {
  private readonly inventory = inject(InventoryService);
  private readonly links = inject(InventoryObjectLinks);

  resolve(target: InventoryTarget, value: unknown, integration: unknown): Observable<InventoryReferenceChoice[]> {
    const values = Array.isArray(value) ? value : [value];
    const integrationId = typeof integration === 'string' && integration ? integration : undefined;
    return from(values.map((item, index) => ({ item, index }))).pipe(
      mergeMap(({ item, index }) => {
        const record = typeof item === 'object' && item !== null && !Array.isArray(item) ? item : null;
        const id = typeof item === 'string' ? item
          : record && 'id' in record && typeof record.id === 'string' ? record.id : null;
        const name = record && 'name' in record && typeof record.name === 'string' && record.name
          ? record.name : id || `Élément ${index + 1}`;
        if (!id) return of({ index, label: name, value: item, href: null });
        const request = this.inventory.getDocument(target, id, integrationId);
        return request.pipe(
          map(() => ({ index, label: name, value: item, href: this.links.url(target, id, integrationId) })),
          catchError((error: unknown) => {
            if (error instanceof HttpErrorResponse && error.status === 404) {
              return of({ index, label: name, value: item, href: null });
            }
            throw error;
          }),
        );
      }, 8),
      toArray(),
      map(items => items.sort((a, b) => a.index - b.index)),
    );
  }
}
