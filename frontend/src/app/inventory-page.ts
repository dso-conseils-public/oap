import { Component, DestroyRef, inject, computed, signal } from '@angular/core';
import { takeUntilDestroyed, toSignal } from '@angular/core/rxjs-interop';
import { FormsModule } from '@angular/forms';
import { MatButtonModule } from '@angular/material/button';
import { Title } from '@angular/platform-browser';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { ColDef, GridApi, GridOptions, ICellRendererParams, themeQuartz } from 'ag-grid-community';
import { EMPTY, Observable, Subject, catchError, combineLatest, distinctUntilChanged, forkJoin, interval, map, startWith, switchMap, takeUntil } from 'rxjs';
import { IntegrationCatalogService, InventoryDefinition, ObjectTypeDefinition } from './integration-catalog.service';
import { MenuSummaryService } from './menu-summary.service';
import { InventoryObjectLinks } from './inventory-object-links';
import { referenceTargets } from './inventory-references';
import {
  InventoryColumn, InventoryDateKind, InventoryDocument, InventoryFilters, InventoryOptions, InventorySchema, InventoryService, isJsonColumn,
} from './inventory.service';
import { ExportRequest, InventoryTable } from './inventory-table';
import { Layout } from './layout';

interface InventoryView extends InventoryDefinition {
  key: number;
  schema: InventorySchema;
  options: InventoryOptions;
  columns: ColDef<InventoryDocument>[];
  gridOptions: GridOptions<InventoryDocument>;
  jsonColumns: string[];
  references: ReturnType<typeof referenceTargets>;
  labels: Map<string, string>;
  storageKey: string;
}

@Component({
  selector: 'app-inventory-page',
  imports: [FormsModule, MatButtonModule, Layout, InventoryTable, RouterLink],
  templateUrl: './inventory-page.html',
  styleUrl: './inventory-page.scss',
})
export class InventoryPage {
  private readonly route = inject(ActivatedRoute);
  private readonly router = inject(Router);
  protected readonly sideFilters = toSignal(this.route.queryParamMap.pipe(map(q => q.get('filtres') === 'volet')), { initialValue: false });
  protected readonly filterSummary = signal('');
  private readonly catalog = inject(IntegrationCatalogService);
  private readonly menuSummary = inject(MenuSummaryService);
  private readonly inventory = inject(InventoryService);
  private readonly links = inject(InventoryObjectLinks);
  private readonly title = inject(Title);
  private readonly destroyRef = inject(DestroyRef);
  private readonly reload = new Subject<void>();
  private readonly contextChanged = new Subject<void>();
  private viewSequence = 0;
  private requestSequence = 0;
  private gridApi?: GridApi<InventoryDocument>;
  private appliedFilters = this.emptyFilters();
  protected filters = this.emptyFilters();
  protected readonly views = signal<InventoryView[]>([]);
  protected readonly metadataLoading = signal(true);
  protected readonly metadataError = signal('');
  protected readonly optionsError = signal('');
  protected readonly filterError = signal('');
  protected readonly loading = signal(false);
  protected readonly empty = signal(false);
  protected readonly emptyHelp = signal(false);
  protected readonly error = signal('');
  /** Message de l'état vide : distingue import suspendu, jamais collecté, filtres et source vide. */
  protected readonly emptyMessage = computed(() => {
    if (!this.empty()) return '';
    const view = this.views()[0];
    if (!view) return '';
    this.menuSummary.version();
    const entry = this.menuSummary.entry(view.model.id, view.definition.id);
    const active = this.appliedFilters;
    const hasFilters = !!(active.instance || active.deleted || active.createdFrom || active.createdTo ||
      active.dateKind || active.dateFrom || active.dateTo || Object.values(active.values).some(value => !!value));
    if (entry && !entry.has_active_import) {
      return entry.suspended_imports > 0
        ? 'Import suspendu : ce type n’est plus collecté, aucun objet en base.'
        : 'Jamais collecté : aucun import actif pour ce type.';
    }
    return hasFilters
      ? 'Collecte active, mais aucun objet ne correspond aux filtres appliqués.'
      : 'Collecte active, mais la source ne renvoie aucun objet de ce type (inventaire vide).';
  });
  protected readonly timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  protected readonly loadDocument = (id: string, row: InventoryDocument) => {
    const view = this.views()[0];
    return this.inventory.getDocument(view.target, id,
      typeof row['instance_id'] === 'string' ? row['instance_id'] : undefined);
  };
  protected readonly loadExport = (request: ExportRequest<InventoryDocument>) => {
    const view = this.views()[0];
    // endRow === 0 : comptage seul (page_size=0, sans documents complets).
    return this.inventory.getPage(view.target, request, view.schema.columns, this.appliedFilters, request.endRow > 0);
  };

  constructor() {
    const inventoryQuery = this.route.queryParamMap.pipe(
      map(q => ({ id: q.get('id'), instance: q.get('instance') ?? q.get('integration') ?? '' })),
      distinctUntilChanged((a, b) => a.id === b.id && a.instance === b.instance),
    );
    combineLatest([this.route.paramMap, inventoryQuery, this.reload.pipe(startWith(undefined))]).pipe(
      switchMap(([params, query]) => {
        const modelId = params.get('modelId') ?? '';
        const type = params.get('type') ?? '';
        // Type connu du résumé mais sans donnée ni import actif : retour à l'accueil.
        if (this.menuSummary.hasSummary(modelId)) {
          const entry = this.menuSummary.entry(modelId, type);
          if (entry && entry.total === 0 && !entry.has_active_import) {
            this.router.navigateByUrl('/');
            return EMPTY;
          }
        }
        this.contextChanged.next();
        this.requestSequence++;
        this.views.set([]);
        this.gridApi = undefined;
        this.metadataLoading.set(true);
        this.metadataError.set('');
        this.optionsError.set('');
        this.error.set('');
        this.filterError.set('');
        this.loading.set(false);
        this.empty.set(false);
        this.emptyHelp.set(false);
        this.filters = this.emptyFilters();
        this.filters.instance = query.instance;
        this.filterSummary.set(query.instance ? `Instance : ${query.instance}` : '');
        this.appliedFilters = { ...this.filters, values: {} };
        return this.inventoryContext(modelId, type).pipe(
          switchMap(context => forkJoin({
            schema: this.inventory.getColumns(context.target),
            options: this.inventory.getFilterOptions(context.target),
          }).pipe(map(metadata => this.createView(context, metadata.schema, metadata.options, query.id)))),
          catchError((error: unknown) => {
            this.metadataLoading.set(false);
            this.metadataError.set(error instanceof Error ? `Impossible de charger cet inventaire : ${error.message}` :
              'Impossible de charger cet inventaire.');
            return EMPTY;
          }),
        );
      }),
      takeUntilDestroyed(),
    ).subscribe(view => {
      this.views.set([view]);
      this.metadataLoading.set(false);
      this.title.setTitle(`OAP - ${view.definition.name}`);
    });
    interval(60000).pipe(takeUntilDestroyed()).subscribe(() => {
      if (document.visibilityState === 'visible') {
        this.gridApi?.refreshInfiniteCache();
        this.refreshOptions();
      }
    });
  }

  protected refreshOptions(): void {
    const view = this.views()[0];
    if (!view) return;
    this.optionsError.set('');
    this.inventory.getFilterOptions(view.target).pipe(
      takeUntil(this.contextChanged), takeUntilDestroyed(this.destroyRef),
    ).subscribe({
      next: options => {
        if (options.tenant !== view.schema.tenant) {
          this.optionsError.set('Le profil des options d’inventaire a changé. Rechargez la page.');
          return;
        }
        this.views.update(views => views.map(current => current.key === view.key ? { ...current, options } : current));
      },
      error: () => this.optionsError.set('Impossible d’actualiser les options de filtre. Les dernières valeurs sont conservées.'),
    });
  }

  /** Contexte d'inventaire : déclaré par le manifeste, ou type custom d'un import manuel
      (définition de repli : nom de l'import, aucun champ déclaré, colonnes lues en base). */
  private inventoryContext(modelId: string, type: string): Observable<InventoryDefinition> {
    return this.catalog.inventory(modelId, type).pipe(
      catchError((error: unknown) => {
        const entry = this.menuSummary.entry(modelId, type);
        if (!entry?.custom) throw error;
        return this.catalog.list().pipe(map(models => {
          const model = models.find(item => item.id === modelId && item.package_api != null);
          if (!model) throw error;
          const definition: ObjectTypeDefinition = {
            id: entry.object_type, name: entry.name, fields: [], filters: [],
            created_field: null, updated_field: null, deleted_field: null, relations: [],
          };
          return { model, definition, target: { integration: modelId, type } };
        }));
      }),
    );
  }

  private createView(context: InventoryDefinition, schema: InventorySchema, options: InventoryOptions, id: string | null): InventoryView {
    if (schema.tenant !== options.tenant) throw new Error('Profil d’inventaire incohérent.');
    const labels = new Map([
      ['id', 'Identifiant'], ['deleted', 'Supprimé'], ['instance_id', 'Instance'],
      ['__oap_deleted_at', 'Suppression constatée par OAP'],
      ...context.definition.fields.map(field => [field.name, field.label ?? field.name] as [string, string]),
    ]);
    this.filters.values = Object.fromEntries(context.definition.filters.map(field => [field, '']));
    this.appliedFilters.values = { ...this.filters.values };
    this.filters.dateKind = this.defaultDateKind(context.definition);
    const schemaColumns: InventoryColumn[] = schema.columns.some(column => column.column_name === 'instance_id')
      ? schema.columns
      : [{ column_name: 'instance_id', data_type: 'text' }, ...schema.columns];
    // Visibles par défaut : instance, status et supprimé si présents, puis on complète dans l'ordre jusqu'à 8.
    const defaultVisible = new Set(
      ['instance_id', 'status', 'deleted'].filter(name => schemaColumns.some(column => column.column_name === name)),
    );
    for (const column of schemaColumns) {
      if (defaultVisible.size >= 8) break;
      if (column.column_name !== '__oap_deleted_at') defaultVisible.add(column.column_name);
    }
    const columns: ColDef<InventoryDocument>[] = schemaColumns.map(column => ({
      colId: column.column_name,
      headerName: labels.get(column.column_name) ?? column.column_name,
      valueGetter: params => params.data?.[column.column_name],
      // Colonnes date : affichage local compact (le tri reste sur la valeur brute côté serveur).
      ...(column.data_type === 'timestamptz' || column.data_type === 'date' ? {
        valueFormatter: (params: { value: unknown }) => {
          if (typeof params.value !== 'string' || !params.value) return '';
          const date = new Date(params.value);
          return Number.isNaN(date.getTime()) ? String(params.value)
            : date.toLocaleString('fr-FR', { day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit' });
        },
      } : {}),
      hide: column.column_name === '__oap_deleted_at' || !defaultVisible.has(column.column_name),
      sortable: !isJsonColumn(column),
      // Les colonnes date ne se filtrent pas en texte : le filtre de période dédié gère les dates.
      filter: isJsonColumn(column) || column.data_type === 'timestamptz' || column.data_type === 'date'
        ? false : 'agTextColumnFilter',
      ...(column.column_name === 'name' && !isJsonColumn(column) ? {
        cellRenderer: (params: ICellRendererParams<InventoryDocument>) => {
          if (!params.data) return '';
          const link = document.createElement('a');
          link.className = 'deployment-link';
          link.href = this.links.url(context.target, params.data.id, params.data['instance_id']);
          link.target = '_blank';
          link.rel = 'noopener';
          link.textContent = String(params.value ?? '');
          return link;
        },
      } : {}),
    }));
    const gridOptions: GridOptions<InventoryDocument> = {
      theme: themeQuartz,
      localeText: {
        contains: 'Contient', startsWith: 'Commence par', endsWith: 'Finit par', equals: 'Égal',
        filterOoo: 'Filtrer…', ariaFilteringOperator: 'Opérateur de filtre', ariaFilterValue: 'Valeur du filtre',
        firstPage: 'Première page', previousPage: 'Page précédente', nextPage: 'Page suivante',
        lastPage: 'Dernière page', page: 'Page', of: 'sur', to: 'à', loadingOoo: 'Chargement…',
      },
      defaultColDef: {
        sortable: true, resizable: true, minWidth: 150, flex: 1,
        filterParams: { filterOptions: ['contains', 'startsWith', 'endsWith', 'equals'], maxNumConditions: 1 },
      },
      rowModelType: 'infinite', pagination: true, paginationPageSize: 25,
      paginationPageSizeSelector: [25, 50, 100, 200], cacheBlockSize: 100, maxBlocksInCache: 10, suppressMultiSort: true,
      ...(id ? { initialState: { filter: { filterModel: { id: { filterType: 'text', type: 'equals', filter: id } } } } } : {}),
      datasource: {
        getRows: params => {
          const sequence = ++this.requestSequence;
          this.error.set('');
          this.empty.set(false);
          this.loading.set(true);
          this.inventory.getPage(context.target, params, schema.columns, this.appliedFilters).pipe(
            takeUntil(this.contextChanged), takeUntilDestroyed(this.destroyRef),
          ).subscribe({
            next: page => {
              if (sequence === this.requestSequence) {
                this.loading.set(false);
                this.empty.set(page.total === 0);
              }
              params.successCallback(page.data, page.total);
            },
            error: (error: unknown) => {
              if (sequence === this.requestSequence) {
                this.loading.set(false);
                this.error.set(error instanceof Error && error.message
                  ? error.message
                  : 'Impossible de charger les objets. Vérifiez votre connexion ou reconnectez-vous.');
              }
              params.failCallback();
            },
          });
        },
      },
    };
    // Keep existing vRA column preferences when opening the new generic routes.
    const legacy = context.model.id === 'vra' && ['deployment', 'resource'].includes(context.definition.id);
    const storageKey = legacy
      ? `oap.${context.definition.id}s.columns.${encodeURIComponent(schema.tenant)}.jsonb-v2`
      : `oap.inventory.columns.${encodeURIComponent(schema.tenant)}.${context.model.id}.${context.definition.id}.jsonb-v2`;
    return {
      ...context, key: ++this.viewSequence, schema, options, columns, gridOptions, labels, storageKey,
      jsonColumns: schema.columns.filter(isJsonColumn).map(column => column.column_name),
      references: referenceTargets(context.model, context.definition),
    };
  }

  private defaultDateKind(definition: InventoryDefinition['definition']): InventoryDateKind {
    return definition.created_field ? 'created' : definition.updated_field ? 'updated' : '';
  }

  private emptyFilters(): InventoryFilters {
    return {
      instance: '', deleted: '', createdFrom: '', createdTo: '', values: {},
      dateKind: '', dateFrom: '', dateTo: '',
    };
  }

  protected onGridReady(api: GridApi<InventoryDocument>): void {
    this.gridApi = api;
  }

  protected applyFilters(): void {
    const from = this.filters.dateFrom ? new Date(this.filters.dateFrom) : null;
    const to = this.filters.dateTo ? new Date(this.filters.dateTo) : null;
    for (const [value, date] of [[this.filters.dateFrom, from], [this.filters.dateTo, to]] as const) {
      if (value && date && (!Number.isFinite(date.getTime()) ||
          this.localDateTime(date) !== (value.length === 16 ? `${value}:00` : value.replace(/\.0+$/, '')))) {
        this.filterError.set('Saisissez une date et une heure valides dans votre fuseau horaire.');
        return;
      }
    }
    if (from && to && from > to) {
      this.filterError.set('La date de début doit précéder la date de fin.');
      return;
    }
    this.filterError.set('');
    this.appliedFilters = {
      ...this.filters, values: { ...this.filters.values },
      deleted: this.filters.dateKind === 'deleted' ? 'true' : this.filters.deleted,
      // An event without bounds does not filter, except "Supprimé" which selects deleted objects.
      dateKind: from || to || this.filters.dateKind === 'deleted' ? this.filters.dateKind : '',
      dateFrom: from?.toISOString() ?? '', dateTo: to?.toISOString() ?? '',
    };
    const { instance, values, deleted, dateKind } = this.appliedFilters;
    const labels = this.views()[0].labels;
    const events = { created: 'Créé', updated: 'Mis à jour', deleted: 'Supprimé' };
    this.filterSummary.set([
      instance && `Instance : ${instance}`,
      ...Object.entries(values).filter(([, value]) => value).map(([key, value]) => `${labels.get(key) ?? key} : ${value}`),
      deleted && `Supprimé : ${deleted === 'true' ? 'oui' : 'non'}`,
      dateKind && (from || to) && `${events[dateKind]} ${from ? 'du ' + from.toLocaleString('fr-FR') : ''} ${to ? 'au ' + to.toLocaleString('fr-FR') : ''}`.trim(),
    ].filter(Boolean).join(' · '));
    this.gridApi?.purgeInfiniteCache();
    this.gridApi?.paginationGoToFirstPage();
  }

  protected changeDateKind(kind: InventoryDateKind): void {
    this.filters.dateKind = kind;
    if (!kind) {
      this.filters.dateFrom = '';
      this.filters.dateTo = '';
    }
    this.filterError.set('');
  }

  protected recentPeriod(days: number): void {
    const now = new Date();
    this.filters.dateTo = this.localDateTime(now);
    this.filters.dateFrom = this.localDateTime(new Date(now.getTime() - days * 86400000));
    this.filterError.set('');
  }

  private localDateTime(date: Date): string {
    return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 19);
  }

  protected clearFilters(): void {
    const definition = this.views()[0].definition;
    this.filters = {
      ...this.emptyFilters(), values: Object.fromEntries(definition.filters.map(field => [field, ''])),
      dateKind: this.defaultDateKind(definition),
    };
    this.gridApi?.setFilterModel(null);
    this.applyFilters();
  }

  protected retry(): void {
    this.gridApi?.refreshInfiniteCache();
  }

  protected refresh(): void {
    this.gridApi?.refreshInfiniteCache();
    this.refreshOptions();
  }

  protected lastCollection(): string {
    const view = this.views()[0];
    if (!view) return '';
    const selected = this.filters.instance;
    const instances = selected
      ? view.options.instances.filter(item => item.id === selected)
      : view.options.instances;
    const dates = instances
      .map(item => item.last_collection)
      .filter((value): value is string => !!value)
      .map(value => new Date(value).getTime())
      .filter(time => !Number.isNaN(time));
    if (!dates.length) return '';
    return new Date(Math.max(...dates)).toLocaleString();
  }

  protected reloadMetadata(): void {
    this.reload.next();
  }
}
