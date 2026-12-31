import { DatePipe } from '@angular/common';
import { Component, DestroyRef, inject, signal } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { MatButtonModule } from '@angular/material/button';
import { ActivatedRoute, RouterLink } from '@angular/router';
import { catchError, forkJoin, of } from 'rxjs';
import { map } from 'rxjs/operators';
import { IntegrationCatalogService, IntegrationModel } from './integration-catalog.service';
import { CollectionStatus, InstanceAdminService, InstanceRow } from './instance-admin.service';
import { Layout } from './layout';

interface InstanceCollection {
  row: InstanceRow;
  status: CollectionStatus | null;
}

const RUN_LABELS: Record<string, string> = {
  SUCCESS: 'Réussi', RUNNING: 'En cours', FAILED: 'Échec', PARTIAL: 'Partiel', ABANDONED: 'Interrompu',
};

@Component({
  selector: 'app-collection-status-page',
  imports: [DatePipe, MatButtonModule, RouterLink, Layout],
  templateUrl: './collection-status-page.html',
  styleUrl: './instance-admin-page.scss',
})
export class CollectionStatusPage {
  private readonly route = inject(ActivatedRoute);
  private readonly catalog = inject(IntegrationCatalogService);
  private readonly admin = inject(InstanceAdminService);
  private readonly destroyRef = inject(DestroyRef);
  protected readonly model = signal<IntegrationModel | null>(null);
  protected readonly rows = signal<InstanceCollection[]>([]);
  protected readonly loading = signal(true);
  protected readonly error = signal('');

  constructor() {
    this.route.paramMap.pipe(takeUntilDestroyed()).subscribe(params => {
      const modelId = params.get('modelId') ?? '';
      this.catalog.list().pipe(takeUntilDestroyed()).subscribe({
        next: models => {
          const model = models.find(item => item.id === modelId && item.package_api != null);
          if (!model) {
            this.error.set('Intégration inconnue.');
            this.loading.set(false);
            return;
          }
          this.model.set(model);
          this.load(model);
        },
        error: () => {
          this.error.set('Impossible de charger les intégrations.');
          this.loading.set(false);
        },
      });
    });
  }

  protected load(model: IntegrationModel): void {
    this.loading.set(true);
    this.error.set('');
    this.admin.list(model).pipe(takeUntilDestroyed(this.destroyRef)).subscribe({
      next: instances => {
        if (!instances.length) {
          this.rows.set([]);
          this.loading.set(false);
          return;
        }
        forkJoin(instances.map(row => this.admin.collection(model, row.account_key).pipe(
          map(status => ({ row, status })),
          catchError(() => of({ row, status: null })),
        ))).subscribe({
          next: rows => {
            this.rows.set(rows);
            this.loading.set(false);
          },
          error: () => {
            this.error.set('Impossible de charger les états des collectes.');
            this.loading.set(false);
          },
        });
      },
      error: () => {
        this.error.set('Impossible de charger les instances.');
        this.loading.set(false);
      },
    });
  }

  protected refresh(): void {
    const model = this.model();
    if (model) this.load(model);
  }

  protected activeCount(status: CollectionStatus | null): number {
    return status?.imports.filter(item => item.state === 'active').length ?? 0;
  }

  protected suspendedCount(status: CollectionStatus | null): number {
    return status?.imports.filter(item => item.state === 'suspended').length ?? 0;
  }

  protected alertCount(status: CollectionStatus | null): number {
    return status?.imports.reduce((total, item) => total + item.alerts.length, 0) ?? 0;
  }

  protected lastRun(status: CollectionStatus | null): { label: string; at: string } | null {
    let found: { label: string; at: string } | null = null;
    for (const item of status?.imports ?? []) {
      if (!item.latest) continue;
      if (!found || item.latest.started_at > found.at) {
        found = { label: RUN_LABELS[item.latest.status] ?? item.latest.status, at: item.latest.started_at };
      }
    }
    return found;
  }

  protected lastPublished(status: CollectionStatus | null): string | null {
    let at: string | null = null;
    for (const item of status?.imports ?? []) {
      if (item.last_success?.finished_at && (!at || item.last_success.finished_at > at)) at = item.last_success.finished_at;
    }
    return at;
  }
}
