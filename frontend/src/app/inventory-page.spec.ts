import { signal } from '@angular/core';
import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { provideRouter, Router } from '@angular/router';
import { RouterTestingHarness } from '@angular/router/testing';
import { GridApi } from 'ag-grid-community';
import { routes } from './app.routes';
import { InventoryDocument } from './inventory.service';
import { InventoryTable } from './inventory-table';
import { inventoryModels } from './inventory-fixtures';
import { MenuSummaryService } from './menu-summary.service';
import { menuSummaryStub } from './menu-summary.testing';

describe('manifest-driven inventory page', () => {
  let http: HttpTestingController;
  const columns = [
    { column_name: 'id', data_type: 'text' }, { column_name: 'phase', data_type: 'text' },
    { column_name: 'group', data_type: 'jsonb' },
    ...Array.from({ length: 7 }, (_, index) => ({ column_name: `extra${index}`, data_type: 'text' })),
  ];

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [provideRouter(routes), provideHttpClient(), provideHttpClientTesting(), { provide: MenuSummaryService, useValue: menuSummaryStub }],
    }).overrideComponent(InventoryTable, { set: { template:
      '<ng-content select="[table-filter]" /><ng-content select="[table-status]" />' } });
    http = TestBed.inject(HttpTestingController);
  });
  afterEach(() => { http.verify(); menuSummaryStub.reset(); });

  function metadata(type = 'asset'): void {
    http.expectOne(`/inventory/lab/${type}/columns`).flush({ tenant: 'tenant', storage_mode: 'jsonb', columns });
    http.expectOne(`/inventory/lab/${type}/filter-options`).flush({
      tenant: 'tenant', instances: [{ id: 'instance-a', name: 'Local' }], values: { phase: ['READY', 'MISSING'] },
    });
  }
  function table(harness: RouterTestingHarness): InventoryTable<InventoryDocument> {
    return harness.routeDebugElement!.query(node => node.componentInstance instanceof InventoryTable).componentInstance;
  }
  async function open(): Promise<RouterTestingHarness> {
    const harness = await RouterTestingHarness.create('/inventory/lab/asset');
    http.expectOne('/integrations/models').flush(inventoryModels);
    metadata();
    harness.detectChanges();
    await harness.fixture.whenStable();
    return harness;
  }
  function rows(view: InventoryTable<InventoryDocument>, success = vi.fn()): void {
    view.gridOptions.datasource!.getRows({
      startRow: 0, endRow: 25, sortModel: [], filterModel: {},
      successCallback: success, failCallback: vi.fn(), context: undefined, api: {} as GridApi,
    });
  }

  it('creates columns, labels, filters and references for an integration unknown to the frontend', async () => {
    const harness = await open();
    const root = harness.routeNativeElement!;
    const view = table(harness);
    expect(root.querySelector('h1')?.textContent).toBe('Équipements');
    expect(root.querySelector('select[name="phase"]')?.textContent).toContain('READY');
    expect(root.querySelector('input[name="dateFrom"][type="datetime-local"]')).toBeTruthy();
    expect(view.target).toEqual({ integration: 'lab', type: 'asset' });
    expect(view.columns.find(column => column.colId === 'phase')?.headerName).toBe('État');
    expect(view.columns.length).toBe(11);
    // Colonne Instance ajoutée en tête ; visibles par défaut : priorités (instance, status, deleted si présents) puis complément dans l'ordre jusqu'à 8.
    expect(view.columns[0].colId).toBe('instance_id');
    expect(view.columns[0].headerName).toBe('Instance');
    expect(view.columns[0].hide).toBe(false);
    expect(view.columns.filter(column => !column.hide).map(column => column.colId))
      .toEqual(['instance_id', 'id', 'phase', 'group', 'extra0', 'extra1', 'extra2', 'extra3']);
    expect(view.columns.find(column => column.colId === 'group')?.filter).toBe(false);
    expect(view.references.get('group')).toEqual({ integration: 'lab', type: 'group' });
    const success = vi.fn();
    rows(view, success);
    http.expectOne(req => req.url === '/inventory/lab/asset/objects').flush({
      data: [{ id: 'asset-1', phase: 'READY', unknown: 'preserved' }], total: 1,
    });
    expect(success).toHaveBeenCalledWith([{ id: 'asset-1', phase: 'READY', unknown: 'preserved' }], 1);
  });

  it('applies declared filters to rows and complete exports, ignoring edits until Apply', async () => {
    const harness = await open();
    const root = harness.routeNativeElement!;
    const view = table(harness);
    const choose = (name: string, value: string) => {
      const select = root.querySelector<HTMLSelectElement>(`select[name="${name}"]`)!;
      select.value = value;
      select.dispatchEvent(new Event('change'));
    };
    choose('instance', 'instance-a');
    choose('phase', 'READY');
    rows(view);
    const before = http.expectOne(req => req.url === '/inventory/lab/asset/objects');
    expect(before.request.params.has('filters')).toBe(false);
    before.flush({ data: [], total: 0 });
    view.apply.emit();
    rows(view);
    const request = http.expectOne(req => req.url === '/inventory/lab/asset/objects');
    expect(request.request.params.get('instance')).toBe('instance-a');
    expect(JSON.parse(request.request.params.get('filters')!)).toEqual([{ field: 'phase', type: 'equals', filter: 'READY' }]);
    request.flush({ data: [], total: 0 });
    choose('phase', 'MISSING');
    view.exportLoader!({ startRow: 0, endRow: 25, sortModel: [], filterModel: {} }).subscribe();
    const exported = http.expectOne(req => req.url === '/inventory/lab/asset/objects');
    expect(exported.request.params.get('page_size')).toBe('-1');
    expect(exported.request.params.get('full_documents')).toBe('true');
    expect(exported.request.params.get('filters')).toBe(request.request.params.get('filters'));
    exported.flush({ data: [], total: 0 });
    view.clear.emit();
    rows(view);
    const cleared = http.expectOne(req => req.url === '/inventory/lab/asset/objects');
    expect(cleared.request.params.has('filters')).toBe(false);
    expect(cleared.request.params.has('instance')).toBe(false);
    cleared.flush({ data: [], total: 0 });
  });

  it('explains the empty state: active collection, suspended import, never collected', async () => {
    menuSummaryStub.setSummary({ model_id: 'lab', object_types: [
      { object_type: 'asset', name: 'Équipements', custom: false, total: 0,
        has_active_import: true, active_imports: 1, suspended_imports: 0 },
    ] });
    const harness = await open();
    const root = harness.routeNativeElement!;
    rows(table(harness));
    http.expectOne(req => req.url === '/inventory/lab/asset/objects').flush({ data: [], total: 0 });
    harness.detectChanges();
    expect(root.textContent).toContain('la source ne renvoie aucun objet');
    const help = Array.from(root.querySelectorAll('button')).find(button => button.textContent?.includes('Pourquoi'))!;
    help.click();
    harness.detectChanges();
    expect(root.querySelector('#empty-help')?.textContent).toContain('Import suspendu');
    expect(root.querySelector('#empty-help')?.textContent).toContain('Jamais collecté');
    menuSummaryStub.setSummary({ model_id: 'lab', object_types: [
      { object_type: 'asset', name: 'Équipements', custom: false, total: 0,
        has_active_import: false, active_imports: 0, suspended_imports: 1 },
    ] });
    harness.detectChanges();
    expect(root.textContent).toContain('Import suspendu : ce type n’est plus collecté');
    menuSummaryStub.setSummary({ model_id: 'lab', object_types: [
      { object_type: 'asset', name: 'Équipements', custom: false, total: 0,
        has_active_import: false, active_imports: 0, suspended_imports: 0 },
    ] });
    harness.detectChanges();
    expect(root.textContent).toContain('Jamais collecté');
    menuSummaryStub.reset();
  });

  it('cancels the previous inventory on navigation and disables unavailable dates', async () => {
    const harness = await open();
    const previous = table(harness);
    const success = vi.fn();
    rows(previous, success);
    const pending = http.expectOne(req => req.url === '/inventory/lab/asset/objects');
    await harness.navigateByUrl('/inventory/lab/group');
    expect(pending.cancelled).toBe(true);
    expect(success).not.toHaveBeenCalled();
    metadata('group');
    harness.detectChanges();
    await harness.fixture.whenStable();
    const next = table(harness);
    expect(next).not.toBe(previous);
    expect(harness.routeNativeElement?.querySelector('h1')?.textContent).toBe('Groupes');
    expect(harness.routeNativeElement?.querySelector('select[name="phase"]')).toBeNull();
    expect(harness.routeNativeElement?.querySelector<HTMLOptionElement>('option[value="created"]')?.disabled).toBe(true);
    expect(harness.routeNativeElement?.querySelector<HTMLOptionElement>('option[value="updated"]')?.disabled).toBe(true);
    expect(harness.routeNativeElement?.querySelector<HTMLInputElement>('input[name="dateFrom"]')?.disabled).toBe(true);
    rows(next);
    const request = http.expectOne(req => req.url === '/inventory/lab/group/objects');
    expect(request.request.params.has('date_kind')).toBe(false);
    request.flush({ data: [], total: 0 });
  });

  it('switches to the side-panel URL without losing the grid or draft filters', async () => {
    const harness = await open();
    const before = table(harness);
    const field = harness.routeNativeElement!.querySelector<HTMLSelectElement>('select[name="phase"]')!;
    field.value = 'READY';
    field.dispatchEvent(new Event('change'));
    harness.routeNativeElement!.querySelector<HTMLAnchorElement>('a[href*="filtres=volet"]')!.click();
    await harness.fixture.whenStable();
    harness.detectChanges();
    expect(table(harness)).toBe(before);
    expect(before.sideFilters).toBe(true);
    expect(field.value).toBe('READY');
    before.apply.emit();
    rows(before);
    const request = http.expectOne(req => req.url.endsWith('/objects'));
    expect(request.request.params.get('filters')).toContain('READY');
    request.flush({ data: [], total: 0 });
  });

  it('rejects inverted dates without applying them to queries', async () => {
    const harness = await open();
    for (const [name, value] of [['dateFrom', '2026-02-01T12:01'], ['dateTo', '2026-02-01T12:00']]) {
      const input = harness.routeNativeElement!.querySelector<HTMLInputElement>(`input[name="${name}"]`)!;
      input.value = value;
      input.dispatchEvent(new Event('input'));
    }
    const view = table(harness);
    view.apply.emit();
    harness.detectChanges();
    expect(harness.routeNativeElement?.textContent).toContain('La date de début doit précéder');
    rows(view);
    const request = http.expectOne(req => req.url === '/inventory/lab/asset/objects');
    expect(request.request.params.has('date_from')).toBe(false);
    request.flush({ data: [], total: 0 });
  });

  it('converts local hours to UTC, keeps applied dates for exports and restores status after deletion mode', async () => {
    const harness = await open();
    const root = harness.routeNativeElement!;
    const view = table(harness);
    const select = (name: string, value: string) => {
      const field = root.querySelector<HTMLSelectElement>(`select[name="${name}"]`)!;
      field.value = value;
      field.dispatchEvent(new Event('change'));
    };
    const from = root.querySelector<HTMLInputElement>('input[name="dateFrom"]')!;
    const to = root.querySelector<HTMLInputElement>('input[name="dateTo"]')!;
    select('deleted', 'false');
    select('dateKind', 'updated');
    from.value = '2026-02-01T10:30:15';
    to.value = '2026-02-01T11:45:30';
    from.dispatchEvent(new Event('input'));
    to.dispatchEvent(new Event('input'));
    rows(view);
    const before = http.expectOne(req => req.url.endsWith('/objects'));
    expect(before.request.params.has('date_from')).toBe(false);
    before.flush({ data: [], total: 0 });
    view.apply.emit();
    rows(view);
    const request = http.expectOne(req => req.url.endsWith('/objects'));
    expect(request.request.params.get('date_kind')).toBe('updated');
    expect(request.request.params.get('date_from')).toBe(new Date('2026-02-01T10:30:15').toISOString());
    expect(request.request.params.get('date_to')).toBe(new Date('2026-02-01T11:45:30').toISOString());
    expect(request.request.params.has('created_from')).toBe(false);
    request.flush({ data: [], total: 0 });
    select('dateKind', 'deleted');
    harness.detectChanges();
    await harness.fixture.whenStable();
    expect(root.querySelector<HTMLSelectElement>('select[name="deleted"]')!.disabled).toBe(true);
    view.exportLoader!({ startRow: 0, endRow: 25, sortModel: [], filterModel: {} }).subscribe();
    const exported = http.expectOne(req => req.url.endsWith('/objects'));
    expect(exported.request.params.get('date_kind')).toBe('updated');
    expect(exported.request.params.get('date_from')).toBe(request.request.params.get('date_from'));
    expect(exported.request.params.get('date_to')).toBe(request.request.params.get('date_to'));
    exported.flush({ data: [], total: 0 });
    view.apply.emit();
    rows(view);
    const removed = http.expectOne(req => req.url.endsWith('/objects'));
    expect(removed.request.params.get('deleted')).toBe('true');
    expect(removed.request.params.get('date_kind')).toBe('deleted');
    removed.flush({ data: [], total: 0 });
    select('dateKind', 'created');
    view.apply.emit();
    rows(view);
    const restored = http.expectOne(req => req.url.endsWith('/objects'));
    expect(restored.request.params.get('deleted')).toBe('false');
    restored.flush({ data: [], total: 0 });
    view.clear.emit();
    rows(view);
    const cleared = http.expectOne(req => req.url.endsWith('/objects'));
    for (const field of ['date_from', 'date_to', 'date_kind', 'deleted']) {
      expect(cleared.request.params.has(field)).toBe(false);
    }
    cleared.flush({ data: [], total: 0 });
    harness.detectChanges();
    await harness.fixture.whenStable();
    expect(root.querySelector<HTMLSelectElement>('select[name="dateKind"]')!.value).toBe('created');
    expect(from.disabled).toBe(false);
    expect(from.value).toBe('');
  });

  it('fills recent periods without applying them and clears only the period', async () => {
    const harness = await open();
    const root = harness.routeNativeElement!;
    const view = table(harness);
    const button = (text: string) => Array.from(root.querySelectorAll('button'))
      .find(button => button.textContent?.trim() === text)!;
    button('7 jours').click();
    harness.detectChanges();
    await harness.fixture.whenStable();
    const from = root.querySelector<HTMLInputElement>('input[name="dateFrom"]')!;
    const to = root.querySelector<HTMLInputElement>('input[name="dateTo"]')!;
    expect(new Date(to.value).getTime() - new Date(from.value).getTime()).toBe(7 * 86400000);
    rows(view);
    const before = http.expectOne(req => req.url.endsWith('/objects'));
    expect(before.request.params.has('date_from')).toBe(false);
    before.flush({ data: [], total: 0 });
    button('Effacer la période').click();
    view.apply.emit();
    rows(view);
    const cleared = http.expectOne(req => req.url.endsWith('/objects'));
    expect(cleared.request.params.has('date_kind')).toBe(false);
    expect(cleared.request.params.has('date_from')).toBe(false);
    cleared.flush({ data: [], total: 0 });
  });

  it('shows metadata failures without an empty success table and permits retry', async () => {
    const harness = await RouterTestingHarness.create('/inventory/lab/asset');
    http.expectOne('/integrations/models').flush(inventoryModels);
    const schema = http.expectOne('/inventory/lab/asset/columns');
    const options = http.expectOne('/inventory/lab/asset/filter-options');
    schema.flush({}, { status: 503, statusText: 'Unavailable' });
    expect(options.cancelled).toBe(true);
    harness.detectChanges();
    expect(harness.routeNativeElement?.querySelector('app-inventory-table')).toBeNull();
    expect(harness.routeNativeElement?.textContent).toContain('Impossible de charger cet inventaire');
    harness.routeNativeElement!.querySelector<HTMLButtonElement>('main [role="alert"] button')!.click();
    metadata();
    harness.detectChanges();
    expect(harness.routeNativeElement?.querySelector('app-inventory-table')).toBeTruthy();
  });

  it('rejects undeclared object types without requesting their data', async () => {
    const harness = await RouterTestingHarness.create('/inventory/lab/not_declared');
    http.expectOne('/integrations/models').flush(inventoryModels);
    harness.detectChanges();
    expect(harness.routeNativeElement?.textContent).toContain('n’est pas déclaré');
    http.expectNone(req => req.url.startsWith('/inventory/'));
  });

  it('opens a custom import type with a fallback definition from the menu summary', async () => {
    menuSummaryStub.setSummary({ model_id: 'lab', object_types: [
      { object_type: 'audit_tmp', name: 'AuditTmp', custom: true, total: 5,
        has_active_import: true, active_imports: 1, suspended_imports: 0 },
    ] });
    const harness = await RouterTestingHarness.create('/inventory/lab/audit_tmp');
    http.expectOne('/integrations/models').flush(inventoryModels);
    metadata('audit_tmp');
    harness.detectChanges();
    await harness.fixture.whenStable();
    const root = harness.routeNativeElement!;
    expect(root.querySelector('h1')?.textContent).toBe('AuditTmp');
    expect(table(harness).target).toEqual({ integration: 'lab', type: 'audit_tmp' });
    menuSummaryStub.reset();
  });

  it('redirects a type with no data and no active import to the default page', async () => {
    menuSummaryStub.setSummary({ model_id: 'lab', object_types: [
      { object_type: 'asset', name: 'Équipements', custom: false, total: 0,
        has_active_import: false, active_imports: 0, suspended_imports: 0 },
    ] });
    const harness = await RouterTestingHarness.create('/inventory/lab/asset');
    http.expectOne('/integrations/models').flush(inventoryModels);
    harness.detectChanges();
    await harness.fixture.whenStable();
    expect(TestBed.inject(Router).url).toBe('/inventory/vra/deployment');
    http.expectNone(req => req.url.startsWith('/inventory/lab/'));
    http.expectOne('/inventory/vra/deployment/columns').flush({ tenant: 'tenant', storage_mode: 'jsonb', columns });
    http.expectOne('/inventory/vra/deployment/filter-options').flush({ tenant: 'tenant', instances: [], values: {} });
  });
});
