import { HttpClient, HttpParams } from '@angular/common/http';
import { Component, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { MatButtonModule } from '@angular/material/button';
import { Deployment, DeploymentSchema, DeploymentsService, FilterOptions } from './deployments.service';
import { Layout } from './layout';
import { ObjectDetails } from './object-details';

interface RelatedDeployment {
  deployment: Record<string, unknown>;
  requests: Record<string, unknown>[];
  resources: Record<string, unknown>[];
  requestsAvailable: boolean;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

@Component({
  selector: 'app-deployment-search-page',
  imports: [FormsModule, MatButtonModule, Layout, ObjectDetails],
  templateUrl: './deployment-search-page.html',
  styleUrl: './deployment-search-page.scss',
})
export class DeploymentSearchPage {
  private readonly service = inject(DeploymentsService);
  private readonly http = inject(HttpClient);
  private searchSequence = 0;
  private detailSequence = 0;
  protected readonly options = signal<FilterOptions | null>(null);
  protected readonly schema = signal<DeploymentSchema | null>(null);
  protected readonly error = signal('');
  protected readonly loading = signal(false);
  protected readonly searched = signal(false);
  protected readonly results = signal<Deployment[]>([]);
  protected readonly total = signal(0);
  protected readonly selected = signal<RelatedDeployment | null>(null);
  protected readonly detailError = signal('');
  protected readonly detailLoading = signal(false);
  protected environment = '';
  protected name = '';
  protected deleted = '';
  protected page = 1;
  protected requestIndex = 0;
  protected resourceIndex = 0;
  private applied = { environment: '', name: '', deleted: '' };

  constructor() {
    this.loadOptions();
    this.loadSchema();
  }

  protected loadOptions(): void {
    this.service.getFilterOptions().subscribe({
      next: options => this.options.set(options),
      error: () => this.error.set('Impossible de charger les environnements.'),
    });
  }

  protected loadSchema(): void {
    this.service.getColumns().subscribe({
      next: schema => this.schema.set(schema),
      error: () => this.error.set('Impossible de charger les colonnes des déploiements.'),
    });
  }

  protected search(): void {
    this.page = 1;
    this.applied = { environment: this.environment, name: this.name, deleted: this.deleted };
    this.loadPage();
  }

  protected loadPage(): void {
    const schema = this.schema();
    if (!schema) {
      this.error.set('Les colonnes des déploiements ne sont pas disponibles.');
      return;
    }
    if (this.applied.name && schema.storageMode === 'jsonb' &&
        !schema.columns.some(column => column.column_name === 'name' && column.data_type !== 'json' && column.data_type !== 'jsonb')) {
      this.error.set('Le filtre par nom est indisponible pour ces déploiements.');
      return;
    }
    const sequence = ++this.searchSequence;
    this.detailSequence++;
    this.detailLoading.set(false);
    this.error.set('');
    this.loading.set(true);
    this.searched.set(true);
    this.results.set([]);
    this.total.set(0);
    this.selected.set(null);
    this.detailError.set('');
    this.service.getPage({
      startRow: (this.page - 1) * 25, endRow: this.page * 25, sortModel: [],
      filterModel: this.applied.name ? { name: { type: 'contains', filter: this.applied.name } } : {},
    }, {
      environment: this.applied.environment, deleted: this.applied.deleted,
      status: '', createdFrom: '', createdTo: '',
    }, schema).subscribe({
      next: page => {
        if (sequence !== this.searchSequence) return;
        this.results.set(page.data);
        this.total.set(page.total);
        this.loading.set(false);
      },
      error: () => {
        if (sequence !== this.searchSequence) return;
        this.loading.set(false);
        this.error.set('Impossible de rechercher les déploiements.');
      },
    });
  }

  protected select(deployment: Deployment): void {
    const sequence = ++this.detailSequence;
    this.selected.set(null);
    this.detailError.set('');
    this.detailLoading.set(true);
    const integrationId = deployment['instance_id'];
    const params = typeof integrationId === 'string'
      ? new HttpParams().set('instance', integrationId) : new HttpParams();
    this.http.get<unknown>(`/inventory/vra/deployment/objects/${encodeURIComponent(deployment.id)}/related`, { params }).subscribe({
      next: response => {
        if (sequence !== this.detailSequence) return;
        this.detailLoading.set(false);
        const relations = isRecord(response) && isRecord(response['relations']) ? response['relations'] : null;
        const resources = relations?.['resources'] ?? [];
        const requests = relations?.['requests'] ?? [];
        if (!isRecord(response) || !relations || !isRecord(response['data']) ||
            response['data']['id'] !== deployment.id ||
            (typeof integrationId === 'string' && response['data']['instance_id'] !== integrationId) ||
            !Array.isArray(requests) || !requests.every(isRecord) ||
            !Array.isArray(resources) || !resources.every(isRecord)) {
          this.detailError.set('La réponse des détails est invalide.');
          return;
        }
        this.requestIndex = 0;
        this.resourceIndex = 0;
        this.selected.set({
          deployment: response['data'],
          requests,
          resources,
          requestsAvailable: 'requests' in relations,
        });
      },
      error: () => {
        if (sequence !== this.detailSequence) return;
        this.detailLoading.set(false);
        this.detailError.set('Impossible de charger les détails du déploiement.');
      },
    });
  }
}
