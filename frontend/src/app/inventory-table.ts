import { Component, ElementRef, EventEmitter, HostListener, Injector, Input, OnChanges, OnDestroy, Output, SimpleChanges, ViewChild, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { MatButtonModule } from '@angular/material/button';
import { AgGridAngular } from 'ag-grid-angular';
import {
  ColDef, ColumnApiModule, GridApi, GridOptions, GridReadyEvent, GridStateModule, ICellRendererParams,
  IGetRowsParams, InfiniteRowModelModule, LocaleModule, ModuleRegistry, PaginationModule, TextFilterModule,
} from 'ag-grid-community';
import { firstValueFrom, Observable } from 'rxjs';
import { downloadExport, ExportColumn, makeClipboardText, makeCsv, makeExcel, makePdf, printExport } from './inventory-export';
import { ObjectDetails } from './object-details';
import { InventoryObjectLinks } from './inventory-object-links';
import { InventoryTarget } from './inventory.service';
import { InventoryReferenceChoice, InventoryReferences } from './inventory-references';

export type ExportRequest<TData> = Pick<IGetRowsParams<TData>, 'startRow' | 'endRow' | 'sortModel' | 'filterModel'>;

ModuleRegistry.registerModules([ColumnApiModule, GridStateModule, InfiniteRowModelModule, LocaleModule, PaginationModule, TextFilterModule]);

interface ColumnChoice {
  id: string;
  label: string;
  visible: boolean;
}

@Component({
  selector: 'app-inventory-table',
  imports: [AgGridAngular, FormsModule, MatButtonModule, ObjectDetails],
  templateUrl: './inventory-table.html',
  styleUrl: './inventory-table.scss',
  host: { '[class.with-rail]': 'sideFilters && panelOpen()' },
})
export class InventoryTable<TData extends object> implements OnChanges, OnDestroy {
  @Input({ required: true }) gridOptions!: GridOptions<TData>;
  @Input({ required: true }) columns!: ColDef<TData>[];
  @Input() jsonColumns: string[] = [];
  @Input() documentLoader: ((id: string, row: TData) => Observable<Record<string, unknown>>) | null = null;
  @Input() target: InventoryTarget | null = null;
  @Input() references: ReadonlyMap<string, InventoryTarget> = new Map();
  @Input() exportLoader: ((request: ExportRequest<TData>) => Observable<{ data: TData[]; total: number }>) | null = null;
  @Input() exportName = 'inventaire';
  @Input() sideFilters = false;
  protected readonly panelOpen = signal(false);
  @Output() apply = new EventEmitter<void>();
  @Output() clear = new EventEmitter<void>();
  @Output() ready = new EventEmitter<GridApi<TData>>();
  @Output() detailOpen = new EventEmitter<void>();

  @ViewChild('columnChooser') private columnChooser?: ElementRef<HTMLDetailsElement>;
  private readonly objectLinks = inject(InventoryObjectLinks);
  private readonly injector = inject(Injector);
  private key: string | null = null;
  private api?: GridApi<TData>;
  private restoring = false;
  protected readonly choices = signal<ColumnChoice[]>([]);
  protected readonly preferenceError = signal('');
  protected readonly exportError = signal('');
  protected readonly exportNotice = signal('');
  protected readonly exporting = signal(false);
  protected readonly gridAvailable = signal(false);
  protected readonly jsonDetail = signal<{ title: string; content?: string; value?: Record<string, unknown>; choices?: InventoryReferenceChoice[]; notice?: string; loading?: boolean; error?: string } | null>(null);
  private detailSequence = 0;
  private pendingWindow: Window | null = null;
  protected definitions: ColDef<TData>[] = [];

  @Input()
  set storageKey(value: string | null) {
    if (this.key === value) return;
    this.key = value;
    this.restoreColumns();
  }

  ngOnChanges(changes: SimpleChanges): void {
    if (Object.keys(changes).every(key => key === 'sideFilters')) return;
    this.closeJson();
    this.definitions = this.columns.map(column => {
      const id = column.colId ?? column.field;
      if (!id || (!this.jsonColumns.includes(id) && !this.references.has(id) && !(id === 'id' && this.target))) return column;
      return {
        ...column,
        cellRenderer: (params: ICellRendererParams<TData>) => this.jsonCell(params, id, column.headerName ?? id),
      };
    });
  }

  private jsonCell(params: ICellRendererParams<TData>, id: string, title: string): HTMLElement | string {
    if (!params.data) return '';
    const row = params.data;
    const entry = Object.entries(row).find(([key]) => key === id);
    if (!entry || entry[1] == null) return '';
    const value: unknown = entry[1];
    const integration = Object.entries(row).find(([key]) => key === 'instance_id')?.[1];
    const href = id === 'id' && this.target && typeof value === 'string' && value
      ? this.objectLinks.url(this.target, value, integration) : null;
    if (href) {
      const link = document.createElement('a');
      link.className = 'deployment-link';
      link.href = href;
      link.target = '_blank';
      link.rel = 'noopener';
      link.textContent = String(value);
      link.setAttribute('aria-label', `Consulter ${title} dans un nouvel onglet`);
      return link;
    }
    const parentId = Object.entries(row).find(([key]) => key === 'id')?.[1];
    let label: string;
    if (this.references.has(id) && typeof value === 'string') {
      label = value;
    } else if (this.documentLoader) {
      if (typeof value !== 'object' || value === null ||
          !('__oap_json_reference__' in value) || typeof value.__oap_json_reference__ !== 'string') {
        return String(value);
      }
      label = value.__oap_json_reference__ === parentId ? 'Voir les détails' : value.__oap_json_reference__;
    } else {
      const nestedId = typeof value === 'object' && value !== null && 'id' in value ? value.id : null;
      label = typeof nestedId === 'string' && nestedId ? nestedId : 'Voir les détails';
    }
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'deployment-link';
    button.textContent = label;
    button.setAttribute('aria-label', `Consulter ${title}`);
    button.addEventListener('click', () => {
      this.detailOpen.emit();
      this.closeJson();
      const sequence = ++this.detailSequence;
      const target = this.references.get(id);
      if (target && this.documentLoader) {
        this.pendingWindow = window.open('about:blank', '_blank');
        if (this.pendingWindow) this.pendingWindow.opener = null;
      }
      if (!this.documentLoader) {
        this.setDetail(title, value);
        return;
      }
      if (typeof parentId !== 'string') {
        this.closePendingWindow();
        this.jsonDetail.set({ title, error: 'Identifiant de l’objet parent invalide.' });
        return;
      }
      this.jsonDetail.set({ title, loading: true });
      this.documentLoader(parentId, row).subscribe({
        next: document => {
          if (sequence !== this.detailSequence) return;
          if (!(id in document)) {
            this.closePendingWindow();
            this.jsonDetail.set({ title, error: 'Ce champ JSON n’existe plus.' });
            return;
          }
          const field = document[id];
          if (!target) {
            this.setDetail(title, field);
            return;
          }
          this.injector.get(InventoryReferences).resolve(target, field, integration).subscribe({
            next: choices => {
              if (sequence !== this.detailSequence) return;
              if (choices.length === 1 && choices[0].href && this.pendingWindow && !this.pendingWindow.closed) {
                this.pendingWindow.location.href = choices[0].href;
                this.pendingWindow = null;
                this.jsonDetail.set(null);
              } else {
                this.closePendingWindow();
                if (!choices.length || (choices.length === 1 && !choices[0].href)) {
                  this.setDetail(title, field);
                } else {
                  this.jsonDetail.set({
                    title, choices,
                    ...(choices.length === 1 ? { notice: 'Ouverture automatique impossible : utilisez le lien ci-dessous.' } : {}),
                  });
                }
              }
            },
            error: () => {
              if (sequence !== this.detailSequence) return;
              this.closePendingWindow();
              this.jsonDetail.set({ title, error: 'Impossible de vérifier les objets dans l’inventaire.' });
            },
          });
        },
        error: () => {
          if (sequence === this.detailSequence) {
            this.closePendingWindow();
            this.jsonDetail.set({ title, error: 'Impossible de charger le document JSON.' });
          }
        },
      });
    });
    return button;
  }

  private setDetail(title: string, value: unknown): void {
    if (typeof value === 'object' && value !== null && !Array.isArray(value)) {
      this.jsonDetail.set({ title, value: Object.fromEntries(Object.entries(value)) });
    } else {
      this.jsonDetail.set({ title, content: JSON.stringify(value, null, 2) });
    }
  }

  closeJson(): void {
    this.detailSequence++;
    this.closePendingWindow();
    this.jsonDetail.set(null);
  }

  ngOnDestroy(): void {
    this.closeJson();
  }

  protected showReference(title: string, choice: InventoryReferenceChoice): void {
    this.setDetail(title, choice.value);
  }

  private closePendingWindow(): void {
    this.pendingWindow?.close();
    this.pendingWindow = null;
  }

  protected closeColumns(): void {
    if (this.columnChooser) this.columnChooser.nativeElement.open = false;
  }

  @HostListener('document:click', ['$event'])
  protected onDocumentClick(event: MouseEvent): void {
    const chooser = this.columnChooser?.nativeElement;
    if (chooser?.open && event.target instanceof Node && !chooser.contains(event.target)) this.closeColumns();
  }

  @HostListener('document:keydown.escape')
  protected onEscape(): void {
    const chooser = this.columnChooser?.nativeElement;
    if (chooser?.open) {
      this.closeColumns();
      chooser.querySelector('summary')?.focus();
    }
  }

  protected async export(format: 'csv' | 'xlsx' | 'pdf' | 'copy' | 'print'): Promise<void> {
    if (!this.api || !this.exportLoader || this.exporting()) return;
    this.exportNotice.set('');
    const state = this.api.getColumnState();
    const columns: ExportColumn[] = state.flatMap(column => {
      const definition = this.columns.find(item => (item.colId ?? item.field) === column.colId);
      if (column.hide || !definition || (!definition.field && !definition.valueGetter)) return [];
      return [{ id: column.colId, label: definition.headerName ?? column.colId }];
    });
    if (!columns.length) {
      this.exportError.set('Choisissez au moins une colonne à exporter.');
      return;
    }
    let printWindow: Window | null = null;
    if (format === 'print') {
      printWindow = window.open('', '_blank');
      if (!printWindow) {
        this.exportError.set('Impression impossible : autorisez les fenêtres contextuelles.');
        return;
      }
    }
    const sortModel = state.flatMap(column => column.sort === 'asc' || column.sort === 'desc'
      ? [{ colId: column.colId, sort: column.sort }] : []);
    const filterModel = this.api.getFilterModel();
    // Comptage léger d'abord (page_size=0) : fiable même avec le modèle de lignes infini paginé.
    const count = await firstValueFrom(this.exportLoader({ startRow: 0, endRow: 0, sortModel, filterModel }));
    const total = count.total;
    if (format === 'xlsx' && total >= 1048576) {
      printWindow?.close();
      this.exportError.set(`Trop de lignes pour Excel (limite 1 048 576) : ${total} lignes. Utilisez le format CSV.`);
      return;
    }
    if (total > 5000 && !window.confirm(
      `Exporter ${total} lignes au format ${format.toUpperCase()} ?\n` +
      `Volume estimé : environ ${Math.max(1, Math.round(total * 2.5 / 1024))} Mo (documents complets, ~2,5 Ko/ligne).`)) {
      printWindow?.close();
      return;
    }
    const request: ExportRequest<TData> = {
      startRow: 0, endRow: 25, sortModel, filterModel,
    };
    this.exportError.set('');
    this.exporting.set(true);
    try {
      const page = await firstValueFrom(this.exportLoader(request));
      if (page.data.length !== page.total) throw new Error('Le nombre de lignes reçues ne correspond pas au total.');
      if (format === 'copy') {
        if (!navigator.clipboard) throw new Error('Le presse-papiers est indisponible dans ce navigateur.');
        await navigator.clipboard.writeText(makeClipboardText(columns, page.data));
        this.exportNotice.set(`${page.data.length} ligne(s) copiée(s).`);
      } else if (format === 'print' && printWindow) {
        printExport(printWindow, columns, page.data, this.exportName);
      } else if (format === 'csv' || format === 'xlsx' || format === 'pdf') {
        const blob = format === 'csv'
          ? new Blob([makeCsv(columns, page.data)], { type: 'text/csv;charset=utf-8' })
          : format === 'xlsx' ? await makeExcel(columns, page.data)
            : await makePdf(columns, page.data, this.exportName);
        downloadExport(blob, `${this.exportName}.${format}`);
      }
    } catch (error) {
      printWindow?.close();
      this.exportError.set(error instanceof Error ? `Export impossible : ${error.message}` : 'Export impossible.');
    } finally {
      this.exporting.set(false);
    }
  }

  protected onGridReady(event: GridReadyEvent<TData>): void {
    this.api = event.api;
    this.gridAvailable.set(true);
    this.restoreColumns();
    this.updateChoices();
    this.ready.emit(event.api);
  }

  protected setColumnVisible(id: string, event: Event): void {
    const input = event.target;
    if (input instanceof HTMLInputElement) this.api?.setColumnsVisible([id], input.checked);
  }

  protected resetColumns(): void {
    this.api?.resetColumnState();
    this.columnsChanged();
  }

  protected columnsChanged(): void {
    this.updateChoices();
    if (this.restoring || !this.api || !this.key) return;
    try {
      const state = this.api.getColumnState().map(column => ({ colId: column.colId, hide: !!column.hide }));
      localStorage.setItem(this.key, JSON.stringify(state));
      this.preferenceError.set('');
    } catch {
      this.preferenceError.set('Impossible d’enregistrer les colonnes dans ce navigateur.');
    }
  }

  private updateChoices(): void {
    if (!this.api) return;
    this.choices.set(this.api.getColumnState().flatMap(state => {
      const column = this.columns.find(item => (item.colId ?? item.field) === state.colId);
      return column ? [{ id: state.colId, label: column.headerName ?? state.colId, visible: !state.hide }] : [];
    }));
  }

  private restoreColumns(): void {
    if (!this.api || !this.key) return;
    try {
      const saved = localStorage.getItem(this.key);
      if (!saved) return;
      const state: unknown = JSON.parse(saved);
      if (!Array.isArray(state) || !state.every(item =>
        typeof item === 'object' && item !== null &&
        typeof item.colId === 'string' && typeof item.hide === 'boolean')) {
        throw new Error('Invalid column preferences');
      }
      this.restoring = true;
      if (!this.api.applyColumnState({ state, applyOrder: true })) {
        this.preferenceError.set('Certaines colonnes enregistrées ne sont plus disponibles.');
      }
      this.updateChoices();
    } catch {
      this.preferenceError.set('Impossible de restaurer les colonnes enregistrées dans ce navigateur.');
    } finally {
      this.restoring = false;
    }
  }
}
