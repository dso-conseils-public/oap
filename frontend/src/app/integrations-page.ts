import { Component, inject, signal } from '@angular/core';
import { RouterLink } from '@angular/router';
import { Layout } from './layout';
import { IntegrationCatalogService, IntegrationModel } from './integration-catalog.service';

@Component({
  selector: 'app-integrations-page',
  imports: [Layout, RouterLink],
  templateUrl: './integrations-page.html',
  styleUrl: './integrations-page.scss',
})
export class IntegrationsPage {
  private readonly catalog = inject(IntegrationCatalogService);
  protected readonly models = signal<IntegrationModel[]>([]);
  protected readonly loading = signal(true);
  protected readonly error = signal('');

  constructor() {
    this.catalog.list().subscribe({
      next: models => {
        this.models.set(models);
        this.loading.set(false);
      },
      error: () => {
        this.error.set('Impossible de charger le catalogue des intégrations.');
        this.loading.set(false);
      },
    });
  }

  protected modelRoute(model: IntegrationModel): string | null {
    return model.instance_fields != null ? `/admin/integrations/${model.id}` : null;
  }
}
