import { HttpClient } from '@angular/common/http';

import { DestroyRef, inject, Injectable, signal } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { NavigationEnd, Router } from '@angular/router';

import { Observable, interval, merge } from 'rxjs';
import { filter, map } from 'rxjs/operators';

import { isRecord } from './inventory.service';


export interface MenuObjectType {
  object_type: string;
  name: string;
  custom: boolean;
  total: number;
  has_active_import: boolean;
  active_imports: number;
  suspended_imports: number;
}

export interface MenuSummary {
  model_id: string;
  object_types: MenuObjectType[];
}

export const MENU_REFRESH_MS = 60_000;


function parseEntry(value: unknown): MenuObjectType {
  if (!isRecord(value) ||
      typeof value['object_type'] !== 'string' || !value['object_type'] ||
      typeof value['name'] !== 'string' || !value['name'] ||
      typeof value['custom'] !== 'boolean' ||
      typeof value['total'] !== 'number' || !Number.isSafeInteger(value['total']) || value['total'] < 0 ||
      typeof value['has_active_import'] !== 'boolean' ||
      typeof value['active_imports'] !== 'number' || !Number.isSafeInteger(value['active_imports']) ||
      typeof value['suspended_imports'] !== 'number' || !Number.isSafeInteger(value['suspended_imports'])) {
    throw new Error('Entrée de résumé de menu invalide.');
  }
  return {
    object_type: value['object_type'], name: value['name'], custom: value['custom'],
    total: value['total'], has_active_import: value['has_active_import'],
    active_imports: value['active_imports'], suspended_imports: value['suspended_imports'],
  };
}

function parseSummary(value: unknown): MenuSummary {
  if (!isRecord(value) || typeof value['model_id'] !== 'string' ||
      !Array.isArray(value['object_types'])) {
    throw new Error('Résumé de menu invalide.');
  }
  const entries = value['object_types'].map(parseEntry);
  if (new Set(entries.map(entry => entry.object_type)).size !== entries.length) {
    throw new Error('Types d’objets dupliqués dans le résumé de menu.');
  }
  return { model_id: value['model_id'], object_types: entries };
}


@Injectable({ providedIn: 'root' })
export class MenuSummaryService {
  private readonly http = inject(HttpClient);
  private readonly router = inject(Router);
  private readonly destroyRef = inject(DestroyRef);

  /** Dernière version reçue par modèle : s’incrémente à chaque rafraîchissement réussi. */
  readonly version = signal(0);
  readonly error = signal('');
  private readonly state = signal<Record<string, MenuSummary>>({});
  readonly summaries = this.state.asReadonly();

  private tracked = new Set<string>();

  constructor() {
    // Poll toutes les 60 s et à chaque navigation pour les modèles suivis ;
    // refresh(modelId) après une action d'administration (ajout/retrait/suspension d'import).
    merge(
      interval(MENU_REFRESH_MS),
      this.router.events.pipe(filter((event): event is NavigationEnd => event instanceof NavigationEnd)),
    ).pipe(takeUntilDestroyed(this.destroyRef)).subscribe(() => this.refreshTracked());
  }

  track(modelIds: string[]): void {
    this.tracked = new Set(modelIds);
    this.refreshTracked();
  }

  refresh(modelId: string): void {
    this.fetch(modelId);
  }

  hasSummary(modelId: string): boolean {
    return this.state()[modelId] !== undefined;
  }

  /** Entrées visibles du menu : au moins une donnée ou un import actif. */
  visibleTypes(modelId: string): MenuObjectType[] {
    const summary = this.state()[modelId];
    if (!summary) return [];
    return summary.object_types.filter(entry => entry.total > 0 || entry.has_active_import);
  }

  entry(modelId: string, objectType: string): MenuObjectType | undefined {
    return this.state()[modelId]?.object_types.find(item => item.object_type === objectType);
  }

  fetch(modelId: string): void {
    this.http.get<unknown>(`/integrations/models/${encodeURIComponent(modelId)}/menu-summary`)
      .pipe(map(parseSummary))
      .subscribe({
        next: summary => {
          this.error.set('');
          this.state.update(current => ({ ...current, [modelId]: summary }));
          this.version.update(value => value + 1);
        },
        error: () => this.error.set('Impossible de charger le résumé des inventaires.'),
      });
  }

  private refreshTracked(): void {
    for (const modelId of this.tracked) this.fetch(modelId);
  }
}
