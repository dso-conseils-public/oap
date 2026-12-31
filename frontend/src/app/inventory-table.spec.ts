import { Component, EventEmitter, Input, Output } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { AgGridAngular } from 'ag-grid-angular';
import { ColDef, GridOptions } from 'ag-grid-community';
import { Observable, Subject, of, throwError } from 'rxjs';
import { ExportRequest, InventoryTable } from './inventory-table';
import { InventoryReferences, InventoryReferenceChoice } from './inventory-references';
import { referenceTargets } from './inventory-references';
import { InventoryTarget } from './inventory.service';
import { inventoryModels } from './inventory-fixtures';

type Row = Record<string, unknown>;

@Component({ selector: 'ag-grid-angular', template: '' })
class GridStub {
  @Input() gridOptions?: GridOptions<Row>;
  @Input() columnDefs?: ColDef<Row>[];
  @Output() gridReady = new EventEmitter();
  @Output() columnVisible = new EventEmitter();
  @Output() columnMoved = new EventEmitter();
}

@Component({
  imports: [InventoryTable],
  template: `<app-inventory-table [gridOptions]="gridOptions" [columns]="columns"
    [jsonColumns]="['project', 'properties', 'resources', 'deployment']" [documentLoader]="useLoader ? loader : null"
    [target]="target" [references]="references" [exportLoader]="exportLoader" />`,
})
class TableHost {
  gridOptions: GridOptions<Row> = {};
  columns: ColDef<Row>[] = [
    { colId: 'id', field: 'id', headerName: 'Identifiant' },
    { colId: 'project', headerName: 'Projet' },
    { colId: 'properties', headerName: 'Propriétés' },
    { colId: 'resources', headerName: 'Ressources' },
    { colId: 'deployment', headerName: 'Déploiement' },
    { colId: 'extra', headerName: 'Extra', hide: true },
  ];
  loader = vi.fn((id: string, _row: Row): Observable<Record<string, unknown>> => of({
    id, project: { id: 'child', name: 'project data' },
    properties: { secret: 'nested data' },
  }));
  useLoader = true;
  target: InventoryTarget | null = null;
  references: ReadonlyMap<string, InventoryTarget> = new Map();
  set objectType(type: string) {
    this.target = { integration: 'vra', type };
    const model = inventoryModels[0];
    this.references = referenceTargets(model, model.object_types.find(item => item.id === type)!);
  }
  exportLoader = vi.fn((_request: ExportRequest<Row>) => of<{ data: Row[]; total: number }>({ data: [], total: 1 }));
}

describe('InventoryTable JSON references', () => {
  const resolve = vi.fn<(target: InventoryTarget, value: unknown, integration: unknown) => Observable<InventoryReferenceChoice[]>>();
  beforeEach(() => {
    resolve.mockReset();
    TestBed.configureTestingModule({ imports: [TableHost], providers: [
      provideRouter([]), { provide: InventoryReferences, useValue: { resolve } },
    ] }).overrideComponent(InventoryTable, {
      remove: { imports: [AgGridAngular] },
      add: { imports: [GridStub] },
    });

  });

  it('loads the clicked JSON field lazily, using its id or the parent id', () => {
    const fixture = TestBed.createComponent(TableHost);
    fixture.detectChanges();
    const grid = fixture.debugElement.query(node => node.componentInstance instanceof GridStub).componentInstance as GridStub;
    const row = {
      id: 'parent',
      instance_id: 'instance-a',
      project: { __oap_json_reference__: 'child' },
      properties: { __oap_json_reference__: 'parent' },
    };
    const projectRenderer = grid.columnDefs!.find(column => column.colId === 'project')!.cellRenderer;
    const project: HTMLButtonElement = projectRenderer({ data: row });
    expect(project.textContent).toBe('child');
    expect(fixture.componentInstance.loader).not.toHaveBeenCalled();
    project.click();
    fixture.detectChanges();
    expect(fixture.componentInstance.loader).toHaveBeenCalledWith('parent', row);
    expect(fixture.nativeElement.textContent).toContain('"name": "project data"');
    expect(fixture.nativeElement.textContent).not.toContain('nested data');

    const propertiesRenderer = grid.columnDefs!.find(column => column.colId === 'properties')!.cellRenderer;
    const properties: HTMLButtonElement = propertiesRenderer({ data: row });
    expect(properties.textContent).toBe('Voir les détails');
    properties.click();
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain('"secret": "nested data"');
    expect(fixture.nativeElement.querySelectorAll('.json-details').length).toBe(1);
    expect(fixture.nativeElement.textContent).not.toContain('project data');
    expect(grid.columnDefs!.find(column => column.colId === 'id')!.cellRenderer).toBeUndefined();
  });

  it('allows hidden fields to be selected', () => {
    const fixture = TestBed.createComponent(TableHost);
    fixture.detectChanges();
    const grid = fixture.debugElement.query(node => node.componentInstance instanceof GridStub).componentInstance as GridStub;
    const setColumnsVisible = vi.fn();
    grid.gridReady.emit({ api: {
      getDisplayedRowCount: () => 2,
      getColumnState: () => fixture.componentInstance.columns.map(column => ({ colId: column.colId, hide: !!column.hide })),
      setColumnsVisible,
    } });
    fixture.detectChanges();
    const labels: HTMLElement[] = Array.from(fixture.nativeElement.querySelectorAll('.column-list label'));
    const extra = labels.find(label => label.textContent?.includes('Extra'))!;
    const input = extra.querySelector('input')!;
    expect(input.checked).toBe(false);
    input.checked = true;
    input.dispatchEvent(new Event('change'));
    expect(setColumnsVisible).toHaveBeenCalledWith(['extra'], true);
  });

  it('reports an error when the requested JSON cannot be loaded', () => {
    const fixture = TestBed.createComponent(TableHost);
    fixture.componentInstance.loader = vi.fn(() => throwError(() => new Error('unavailable')));
    fixture.detectChanges();
    const grid = fixture.debugElement.query(node => node.componentInstance instanceof GridStub).componentInstance as GridStub;
    const renderer = grid.columnDefs!.find(column => column.colId === 'properties')!.cellRenderer;
    const button: HTMLButtonElement = renderer({
      data: { id: 'parent', properties: { __oap_json_reference__: 'parent' } },
    });

    button.click();
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain('Impossible de charger le document JSON.');
  });

  it.each(['deployment', 'resource'] as const)('opens a %s identifier as a scoped object form', type => {
    const fixture = TestBed.createComponent(TableHost);
    fixture.componentInstance.objectType = type;
    fixture.detectChanges();
    const grid = fixture.debugElement.query(node => node.componentInstance instanceof GridStub).componentInstance as GridStub;
    const renderer = grid.columnDefs!.find(column => column.colId === 'id')!.cellRenderer;
    const link: HTMLAnchorElement = renderer({ data: { id: 'id / 1', instance_id: 'instance a' } });
    const url = new URL(link.href);
    expect(url.pathname).toContain(`/inventory/vra/${type}/object`);
    expect(url.searchParams.get('id')).toBe('id / 1');
    expect(url.searchParams.get('instance')).toBe('instance a');
    expect(link.target).toBe('_blank');
    expect(link.rel).toBe('noopener');
    expect(fixture.componentInstance.loader).not.toHaveBeenCalled();
  });

  it.each([
    ['deployment', 'resources', 'resource'],
    ['resource', 'deployment', 'deployment'],
  ] as const)('opens a single stored %s reference on %s', (source, column, target) => {
    const fixture = TestBed.createComponent(TableHost);
    fixture.componentInstance.objectType = source;
    const value = column === 'resources' ? [{ id: 'child' }] : { id: 'child' };
    fixture.componentInstance.loader = vi.fn(() => of({ id: 'parent', [column]: value }));
    resolve.mockReturnValue(of([{ label: 'child', value, href: '/app/object/child' }]));
    const tab = { closed: false, location: { href: '' }, close: vi.fn(), opener: null } as unknown as Window;
    const open = vi.spyOn(window, 'open').mockReturnValue(tab);
    try {
      fixture.detectChanges();
      const grid = fixture.debugElement.query(node => node.componentInstance instanceof GridStub).componentInstance as GridStub;
      const renderer = grid.columnDefs!.find(item => item.colId === column)!.cellRenderer;
      const button: HTMLButtonElement = renderer({
        data: { id: 'parent', instance_id: 'instance-a', [column]: { __oap_json_reference__: 'parent' } },
      });
      button.click();
      fixture.detectChanges();
      expect(resolve).toHaveBeenCalledWith({ integration: 'vra', type: target }, value, 'instance-a');
      expect(tab.location.href).toBe('/app/object/child');
      expect(fixture.nativeElement.querySelector('.json-details')).toBeNull();
    } finally { open.mockRestore(); }
  });

  it('offers multiple references and displays absent objects in the same panel', () => {
    const fixture = TestBed.createComponent(TableHost);
    fixture.componentInstance.objectType = 'deployment';
    fixture.componentInstance.loader = vi.fn(() => of({ id: 'parent', resources: [{ id: 'a' }, { id: 'b' }] }));
    resolve.mockReturnValue(of([
      { label: 'Present', value: { id: 'a' }, href: '/app/object/resource?id=a' },
      { label: 'Absent', value: { id: 'b', extra: 'preserved' }, href: null },
    ]));
    const tab = { closed: false, location: { href: '' }, close: vi.fn(), opener: null } as unknown as Window;
    const open = vi.spyOn(window, 'open').mockReturnValue(tab);
    try {
      fixture.detectChanges();
      const grid = fixture.debugElement.query(node => node.componentInstance instanceof GridStub).componentInstance as GridStub;
      const renderer = grid.columnDefs!.find(item => item.colId === 'resources')!.cellRenderer;
      const button: HTMLButtonElement = renderer({ data: { id: 'parent', resources: { __oap_json_reference__: 'parent' } } });
      button.click();
      fixture.detectChanges();
      expect(tab.close).toHaveBeenCalled();
      const link: HTMLAnchorElement = fixture.nativeElement.querySelector('.json-details a');
      expect(link.getAttribute('href')).toBe('/app/object/resource?id=a');
      expect(link.target).toBe('_blank');
      const buttons = (fixture.nativeElement as HTMLElement).querySelectorAll<HTMLButtonElement>('.json-details button');
      const absent = Array.from(buttons).find(item => item.textContent?.includes('Absent'))!;
      absent.click();
      fixture.detectChanges();
      expect(fixture.nativeElement.textContent).toContain('preserved');
    } finally { open.mockRestore(); }
  });

  it('closes the reserved tab and shows a missing reference or lookup error', () => {
    const fixture = TestBed.createComponent(TableHost);
    fixture.componentInstance.objectType = 'resource';
    fixture.componentInstance.loader = vi.fn(() => of({ id: 'parent', deployment: { id: 'missing', name: 'local' } }));
    const tab = { closed: false, location: { href: '' }, close: vi.fn(), opener: null } as unknown as Window;
    const open = vi.spyOn(window, 'open').mockReturnValue(tab);
    try {
      fixture.detectChanges();
      const grid = fixture.debugElement.query(node => node.componentInstance instanceof GridStub).componentInstance as GridStub;
      const renderer = grid.columnDefs!.find(item => item.colId === 'deployment')!.cellRenderer;
      const button: HTMLButtonElement = renderer({ data: { id: 'parent', deployment: { __oap_json_reference__: 'missing' } } });
      resolve.mockReturnValueOnce(of([{ label: 'local', value: { id: 'missing' }, href: null }]))
        .mockReturnValueOnce(throwError(() => new Error('offline')));
      button.click();
      fixture.detectChanges();
      expect(tab.close).toHaveBeenCalled();
      expect(fixture.nativeElement.textContent).toContain('local');
      button.click();
      fixture.detectChanges();
      expect(fixture.nativeElement.textContent).toContain('Impossible de vérifier les objets');
    } finally { open.mockRestore(); }
  });

  it('does not open a stale tab after another field is selected', () => {
    const fixture = TestBed.createComponent(TableHost);
    fixture.componentInstance.objectType = 'deployment';
    const pending = new Subject<InventoryReferenceChoice[]>();
    fixture.componentInstance.loader = vi.fn(() => of({ id: 'parent', resources: [{ id: 'a' }], properties: { x: 1 } }));
    resolve.mockReturnValue(pending);
    const tab = { closed: false, location: { href: '' }, close: vi.fn(), opener: null } as unknown as Window;
    const open = vi.spyOn(window, 'open').mockReturnValue(tab);
    try {
      fixture.detectChanges();
      const grid = fixture.debugElement.query(node => node.componentInstance instanceof GridStub).componentInstance as GridStub;
      const row = { id: 'parent', resources: { __oap_json_reference__: 'parent' }, properties: { __oap_json_reference__: 'parent' } };
      const resource: HTMLButtonElement = grid.columnDefs!.find(item => item.colId === 'resources')!.cellRenderer({ data: row });
      const properties: HTMLButtonElement = grid.columnDefs!.find(item => item.colId === 'properties')!.cellRenderer({ data: row });
      resource.click();
      properties.click();
      pending.next([{ label: 'a', value: {}, href: '/app/object/resource?id=a' }]);
      fixture.detectChanges();
      expect(tab.close).toHaveBeenCalled();
      expect(tab.location.href).toBe('');
      expect(fixture.nativeElement.textContent).toContain('"x": 1');
    } finally { open.mockRestore(); }
  });

  it('offers the resolved link when the browser blocks the automatic tab', () => {
    const fixture = TestBed.createComponent(TableHost);
    fixture.componentInstance.objectType = 'deployment';
    fixture.componentInstance.loader = vi.fn(() => of({ id: 'parent', resources: [{ id: 'a' }] }));
    resolve.mockReturnValue(of([{ label: 'VM', value: { id: 'a' }, href: '/app/object/resource?id=a' }]));
    const open = vi.spyOn(window, 'open').mockReturnValue(null);
    try {
      fixture.detectChanges();
      const grid = fixture.debugElement.query(node => node.componentInstance instanceof GridStub).componentInstance as GridStub;
      const renderer = grid.columnDefs!.find(item => item.colId === 'resources')!.cellRenderer;
      const button: HTMLButtonElement = renderer({ data: { id: 'parent', resources: { __oap_json_reference__: 'parent' } } });
      button.click();
      fixture.detectChanges();
      expect(fixture.nativeElement.textContent).toContain('Ouverture automatique impossible');
      expect(fixture.nativeElement.querySelector('.json-details a').textContent).toBe('VM');
    } finally { open.mockRestore(); }
  });

  it('closes the column chooser explicitly, on outside click and with Escape', () => {
    const fixture = TestBed.createComponent(TableHost);
    fixture.detectChanges();
    const chooser: HTMLDetailsElement = fixture.nativeElement.querySelector('.columns');
    chooser.open = true;
    const close = Array.from(chooser.querySelectorAll('button')).find(button => button.textContent?.trim() === 'Fermer')!;
    close.click();
    expect(chooser.open).toBe(false);
    chooser.open = true;
    document.body.click();
    expect(chooser.open).toBe(false);
    chooser.open = true;
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }));
    expect(chooser.open).toBe(false);
  });
  it('exports using the current column filters and sort, and reports incomplete results', async () => {
    const fixture = TestBed.createComponent(TableHost);
    fixture.detectChanges();
    const grid = fixture.debugElement.query(node => node.componentInstance instanceof GridStub).componentInstance as GridStub;
    grid.gridReady.emit({ api: {
      getDisplayedRowCount: () => 2,
      getColumnState: () => [{ colId: 'id', hide: false, sort: 'desc' }],
      getFilterModel: () => ({ id: { type: 'equals', filter: 'p1' } }),
    } });
    fixture.detectChanges();
    const button: HTMLButtonElement = [...fixture.nativeElement.querySelectorAll('button')]
      .find((item: HTMLButtonElement) => item.textContent?.includes('Exporter CSV'))!;
    button.click();
    await fixture.whenStable();
    fixture.detectChanges();
    expect(fixture.componentInstance.exportLoader).toHaveBeenCalledWith({
      startRow: 0, endRow: 25, sortModel: [{ colId: 'id', sort: 'desc' }],
      filterModel: { id: { type: 'equals', filter: 'p1' } },
    });
    expect(fixture.nativeElement.textContent).toContain('ne correspond pas au total');
  });

  it('asks for confirmation above 5000 rows and aborts when refused', async () => {
    const fixture = TestBed.createComponent(TableHost);
    fixture.componentInstance.exportLoader = vi.fn(() => of({ data: [], total: 20011 }));
    fixture.detectChanges();
    const grid = fixture.debugElement.query(node => node.componentInstance instanceof GridStub).componentInstance as GridStub;
    grid.gridReady.emit({ api: {
      getDisplayedRowCount: () => 20011,
      getColumnState: () => [{ colId: 'id', hide: false }],
      getFilterModel: () => ({}),
    } });
    fixture.detectChanges();
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(false);
    const button: HTMLButtonElement = [...fixture.nativeElement.querySelectorAll('button')]
      .find((item: HTMLButtonElement) => item.textContent?.includes('Exporter CSV'))!;
    button.click();
    await fixture.whenStable();
    expect(confirmSpy).toHaveBeenCalledOnce();
    expect(confirmSpy.mock.calls[0][0]).toContain('20011 lignes');
    const calls = (fixture.componentInstance.exportLoader as ReturnType<typeof vi.fn>).mock.calls;
    expect(calls.length).toBe(1);
    expect(calls[0][0].endRow).toBe(0);
    confirmSpy.mockRestore();
  });

  it('refuses Excel beyond the 1 048 576 row limit before loading', async () => {
    const fixture = TestBed.createComponent(TableHost);
    fixture.componentInstance.exportLoader = vi.fn(() => of({ data: [], total: 1048576 }));
    fixture.detectChanges();
    const grid = fixture.debugElement.query(node => node.componentInstance instanceof GridStub).componentInstance as GridStub;
    grid.gridReady.emit({ api: {
      getDisplayedRowCount: () => 1048576,
      getColumnState: () => [{ colId: 'id', hide: false }],
      getFilterModel: () => ({}),
    } });
    fixture.detectChanges();
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(true);
    const button: HTMLButtonElement = [...fixture.nativeElement.querySelectorAll('button')]
      .find((item: HTMLButtonElement) => item.textContent?.includes('Exporter Excel'))!;
    button.click();
    await fixture.whenStable();
    fixture.detectChanges();
    expect(confirmSpy).not.toHaveBeenCalled();
    const calls = (fixture.componentInstance.exportLoader as ReturnType<typeof vi.fn>).mock.calls;
    expect(calls.length).toBe(1);
    expect(calls[0][0].endRow).toBe(0);
    expect(fixture.nativeElement.textContent).toContain('Trop de lignes pour Excel');
    confirmSpy.mockRestore();
  });

  it('copies all returned rows and reports success', async () => {
    const fixture = TestBed.createComponent(TableHost);
    fixture.componentInstance.exportLoader = vi.fn((_request: ExportRequest<Row>) => of({
      data: [{ id: 'one' }, { id: 'two' }], total: 2,
    }));
    fixture.detectChanges();
    const grid = fixture.debugElement.query(node => node.componentInstance instanceof GridStub).componentInstance as GridStub;
    grid.gridReady.emit({ api: {
      getDisplayedRowCount: () => 2,
      getColumnState: () => [{ colId: 'id', hide: false }],
      getFilterModel: () => ({}),
    } });
    const original = Object.getOwnPropertyDescriptor(navigator, 'clipboard');
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } });
    try {
      fixture.detectChanges();
      const buttons: HTMLButtonElement[] = Array.from(fixture.nativeElement.querySelectorAll('button'));
      buttons.find(button => button.textContent?.trim() === 'Copier')!.click();
      await fixture.whenStable();
      fixture.detectChanges();
      expect(writeText).toHaveBeenCalledWith('"Identifiant"\r\n"one"\r\n"two"');
      expect(fixture.nativeElement.textContent).toContain('2 ligne(s) copiée(s)');
    } finally {
      if (original) Object.defineProperty(navigator, 'clipboard', original);
      else Reflect.deleteProperty(navigator, 'clipboard');
    }
  });

  it('reports a blocked print window without requesting data', () => {
    const fixture = TestBed.createComponent(TableHost);
    fixture.detectChanges();
    const grid = fixture.debugElement.query(node => node.componentInstance instanceof GridStub).componentInstance as GridStub;
    grid.gridReady.emit({ api: {
      getDisplayedRowCount: () => 2,
      getColumnState: () => [{ colId: 'id', hide: false }],
      getFilterModel: () => ({}),
    } });
    const open = vi.spyOn(window, 'open').mockReturnValue(null);
    try {
      fixture.detectChanges();
      const buttons: HTMLButtonElement[] = Array.from(fixture.nativeElement.querySelectorAll('button'));
      buttons.find(button => button.textContent?.trim() === 'Imprimer')!.click();
      fixture.detectChanges();
      expect(fixture.nativeElement.textContent).toContain('autorisez les fenêtres contextuelles');
      expect(fixture.componentInstance.exportLoader).not.toHaveBeenCalled();
    } finally {
      open.mockRestore();
    }
  });
});

describe('InventoryTable initial filter', () => {
  it('requests the grid data using the initial exact id filter', async () => {
    TestBed.configureTestingModule({ imports: [TableHost], providers: [provideRouter([])] });
    const fixture = TestBed.createComponent(TableHost);
    const getRows = vi.fn(params => params.successCallback([], 0));
    fixture.componentInstance.columns = [{ colId: 'id', field: 'id', filter: 'agTextColumnFilter' }];
    fixture.componentInstance.gridOptions = {
      rowModelType: 'infinite',
      initialState: { filter: { filterModel: { id: { filterType: 'text', type: 'equals', filter: 'dep-1' } } } },
      datasource: { getRows },
    };
    fixture.detectChanges();
    await fixture.whenStable();
    await vi.waitFor(() => expect(getRows).toHaveBeenCalled());
    expect(getRows.mock.calls[0][0].filterModel).toEqual({ id: { filterType: 'text', type: 'equals', filter: 'dep-1' } });
  });
});
