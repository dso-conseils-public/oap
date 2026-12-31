import { HttpErrorResponse } from '@angular/common/http';
import { Component, inject, signal } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { MatButtonModule } from '@angular/material/button';
import { ActivatedRoute, RouterLink } from '@angular/router';
import { EMPTY, Subject, catchError, combineLatest, map, startWith, switchMap } from 'rxjs';
import { IntegrationCatalogService } from './integration-catalog.service';
import { InventoryObjectLinks } from './inventory-object-links';
import { InventoryService } from './inventory.service';
import { JsonForm } from './json-form';
import { Layout } from './layout';

@Component({
  selector: 'app-inventory-object-page',
  imports: [JsonForm, Layout, MatButtonModule, RouterLink],
  template: `
    <app-layout tenant="OAP">
      <main>
        <a class="back-link" [routerLink]="backTarget()" [queryParams]="backQuery()">← Retour à l’inventaire</a>
        <h1>{{ heading() }}</h1>
        <p>Document actuel · lecture seule</p>
        @if (loading()) { <p role="status">Chargement du document…</p> }
        @if (error()) {
          <p class="error" role="alert">{{ error() }}
            <button mat-button type="button" (click)="retry()">Réessayer</button>
          </p>
          @if (instanceChoices().length) {
            <nav aria-label="Choisir l'instance">
              @for (choice of instanceChoices(); track choice.id) {
                <a mat-button [routerLink]="[]" [queryParams]="{ id: route.snapshot.queryParamMap.get('id'), instance: choice.id }">
                  {{ choice.name }} ({{ choice.id }})
                </a>
              }
            </nav>
          }
        }
        @if (document(); as data) {
          <section aria-label="Champs de l’objet">
            <app-json-form [data]="data" />
          </section>
          @for (group of related(); track group.name) {
            <section class="relations">
              <h2>{{ group.label }}</h2>
              @if (!group.items.length) { <p>Aucun objet lié.</p> }
              <ul>
                @for (item of group.items; track item.href) {
                  <li><a [href]="item.href" target="_blank" rel="noopener">{{ item.label }}</a></li>
                }
              </ul>
            </section>
          }
        }
      </main>
    </app-layout>
  `,
  styles: [`
    main { padding: 1.5rem; }
    h1 { margin: 0 0 .4rem; overflow-wrap: anywhere; }
    .back-link { color: var(--oap-accent); text-decoration: none; }
    .back-link:hover { text-decoration: underline; }
    .back-link:focus-visible { outline: 2px solid var(--oap-accent); outline-offset: 3px; }
    section { padding: 1rem; background: var(--oap-surface); border: 1px solid var(--oap-border); border-radius: 10px; }
    .error { padding: .75rem; color: var(--oap-error); background: var(--oap-error-background); border-radius: 6px; }
    .relations { margin-top: 1rem; }
    a { color: var(--oap-accent); }
    @media (max-width: 800px) { main { padding: 1rem; } }
  `],
})
export class InventoryObjectPage {
  protected readonly route = inject(ActivatedRoute);
  private readonly catalog = inject(IntegrationCatalogService);
  private readonly inventory = inject(InventoryService);
  private readonly links = inject(InventoryObjectLinks);
  private readonly reload = new Subject<void>();
  protected readonly document = signal<Record<string, unknown> | null>(null);
  protected readonly loading = signal(false);
  protected readonly error = signal('');
  protected readonly instanceChoices = signal<{ id: string; name: string }[]>([]);
  protected readonly heading = signal('Fiche d’inventaire');
  protected readonly related = signal<{ name: string; label: string; items: { label: string; href: string }[] }[]>([]);

  constructor() {
    combineLatest([this.route.paramMap, this.route.queryParamMap, this.reload.pipe(startWith(undefined))]).pipe(
      switchMap(([params, query]) => {
        const type = params.get('type');
        const id = query.get('id');
        const integration = params.get('modelId');
        const instance = query.get('instance') || undefined;
        this.document.set(null);
        this.related.set([]);
        this.error.set('');
        this.instanceChoices.set([]);
        this.loading.set(false);
        this.heading.set('Fiche d’inventaire');
        if (!integration || !type || !id) {
          this.error.set('Type ou identifiant de l’objet invalide.');
          return EMPTY;
        }
        this.loading.set(true);
        return this.catalog.inventory(integration, type).pipe(
          switchMap(context => {
            this.heading.set(context.definition.name);
            return this.inventory.getRelated(context.target, id, instance).pipe(map(response => {
              const groups = context.definition.relations.map(relation => {
                const rows = response.relations[relation.name];
                if (!rows) throw new Error('Relation déclarée absente de la réponse.');
                const target = { integration, type: relation.object_type };
                return {
                  name: relation.name,
                  label: context.definition.fields.find(field => field.name === relation.name)?.label ??
                    context.model.object_types.find(item => item.id === relation.object_type)?.name ?? relation.name,
                  items: rows.map(row => ({
                    label: typeof row['name'] === 'string' && row['name'] ? row['name'] : row.id,
                    href: this.links.url(target, row.id, row['instance_id']),
                  })),
                };
              });
              return { document: response.data, groups };
            }));
          }),
          catchError((error: unknown) => {
            this.loading.set(false);
            if (error instanceof HttpErrorResponse && error.status === 404) {
              this.error.set('Objet introuvable dans cet inventaire.');
            } else if (error instanceof HttpErrorResponse && error.status === 409) {
              const detail = (error.error as { detail?: unknown })?.detail;
              const instances = (typeof detail === 'object' && detail !== null && Array.isArray((detail as { instances?: unknown }).instances))
                ? (detail as { instances: { id: string; name: string }[] }).instances.filter(
                    item => typeof item?.id === 'string' && typeof item?.name === 'string') : [];
              if (instances.length > 1) {
                this.instanceChoices.set(instances);
                this.error.set('Instance non précisée : choisissez celle à afficher.');
              } else {
                this.error.set('Plusieurs instances contiennent cet identifiant : ouvrez la fiche depuis le tableau.');
              }
            } else if (error instanceof HttpErrorResponse && (error.status === 401 || error.status === 403)) {
              this.error.set('Accès refusé ou session expirée. Reconnectez-vous.');
            } else {
              this.error.set('Impossible de charger le document.');
            }
            return EMPTY;
          }),
        );
      }),
      takeUntilDestroyed(),
    ).subscribe(result => {
      this.document.set(result.document);
      this.related.set(result.groups);
      this.loading.set(false);
    });
  }

  protected retry(): void {
    this.reload.next();
  }

  protected backTarget(): (string | null)[] {
    const params = this.route.snapshot.paramMap;
    return ['/inventory', params.get('modelId'), params.get('type')];
  }

  protected backQuery(): Record<string, string> {
    const query = this.route.snapshot.queryParamMap;
    const result: Record<string, string> = {};
    const instance = query.get('instance');
    const filtres = query.get('filtres');
    if (instance) result['instance'] = instance;
    if (filtres) result['filtres'] = filtres;
    return result;
  }
}
