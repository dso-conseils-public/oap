import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { computed, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter, Router } from '@angular/router';
import { RouterTestingHarness } from '@angular/router/testing';
import { routes } from './app.routes';
import { InventoryTable } from './inventory-table';
import { inventoryModels } from './inventory-fixtures';
import { SessionService } from './session.service';
import { MenuSummaryService } from './menu-summary.service';
import { menuSummaryStub } from './menu-summary.testing';

const sessionRole = signal<'admin' | 'anonymous'>('anonymous');
const sessionStub = {
  role: sessionRole,
  username: signal<string | null>(null),
  adminEnabled: signal(true),
  isAdmin: computed(() => sessionRole() === 'admin'),
  ensureLoaded: () => undefined,
  ready: Promise.resolve(),
};

describe('lazy inventory routes', () => {
  let http: HttpTestingController;
  beforeEach(() => {
    sessionStub.role.set('anonymous');
    TestBed.configureTestingModule({
      providers: [provideRouter(routes), provideHttpClient(), provideHttpClientTesting(), { provide: MenuSummaryService, useValue: menuSummaryStub },
        { provide: SessionService, useValue: sessionStub }],
    }).overrideComponent(InventoryTable, { set: { template: '' } });
    http = TestBed.inject(HttpTestingController);
  });
  afterEach(() => http.verify());

  function metadata(type: string): void {
    http.expectOne(`/inventory/vra/${type}/columns`).flush({
      tenant: 'tenant', storage_mode: 'jsonb', columns: [{ column_name: 'id', data_type: 'text' }],
    });
    http.expectOne(`/inventory/vra/${type}/filter-options`).flush({ tenant: 'tenant', instances: [], values: {} });
  }

  it('keeps old resources links and navigates to generated pages', async () => {
    const harness = await RouterTestingHarness.create('/resources');
    http.expectOne('/integrations/models').flush(inventoryModels);
    metadata('resource');
    harness.detectChanges();
    expect(TestBed.inject(Router).url).toBe('/inventory/vra/resource');
    expect(harness.routeNativeElement?.querySelector('h1')?.textContent).toBe('Ressources');
    harness.routeNativeElement!.querySelector<HTMLAnchorElement>('a[href="/inventory/vra/deployment"]')!.click();
    await harness.fixture.whenStable();
    metadata('deployment');
    harness.detectChanges();
    expect(TestBed.inject(Router).url).toBe('/inventory/vra/deployment');
    expect(harness.routeNativeElement?.querySelector('h1')?.textContent).toBe('Déploiements');
  });

  it('preserves the exact identifier and instance in a legacy home link', async () => {
    const harness = await RouterTestingHarness.create('/?id=deployment%2F1&integration=instance-a');
    http.expectOne('/integrations/models').flush(inventoryModels);
    metadata('deployment');
    harness.detectChanges();
    const table = harness.routeDebugElement!.query(node => node.componentInstance instanceof InventoryTable)
      .componentInstance as InventoryTable<object>;
    expect(table.gridOptions.initialState?.filter?.filterModel).toEqual({
      id: { filterType: 'text', type: 'equals', filter: 'deployment/1' },
    });
    table.exportLoader!({ startRow: 0, endRow: 25, sortModel: [], filterModel: {} }).subscribe();
    const request = http.expectOne(req => req.url === '/inventory/vra/deployment/objects');
    expect(request.request.params.get('instance')).toBe('instance-a');
    request.flush({ data: [], total: 0 });
  });

  it('opens the inventory group of the page reached directly', async () => {
    const harness = await RouterTestingHarness.create('/inventory/vra/workflow');
    const workflow = { id: 'workflow', name: 'Workflows', fields: [], filters: [], relations: [] };
    http.expectOne('/integrations/models').flush([{ ...inventoryModels[0], object_types: [workflow],
      default_imports: [{ path: '/vco/api/workflows', object_type: 'workflow' }] }]);
    metadata('workflow');
    harness.detectChanges();
    await harness.fixture.whenStable();
    harness.detectChanges();
    const leaf = harness.routeNativeElement!.querySelector('nav a[aria-current="page"]')!;
    const branch = leaf.closest('details')!;
    expect(branch.open).toBe(true);
    expect(branch.querySelector('summary')?.textContent).toContain('Orchestrator (vRO)');
  });

  it('redirects anonymous users away from admin pages', async () => {
    const harness = await RouterTestingHarness.create('/admin/integrations');
    http.expectOne('/integrations/models').flush(inventoryModels);
    metadata('deployment');
    await harness.fixture.whenStable();
    expect(TestBed.inject(Router).url).toBe('/inventory/vra/deployment');
  });

  it('redirects unknown URLs, such as the removed /admin/modeles page, to the deployment inventory', async () => {
    sessionStub.role.set('admin');
    const harness = await RouterTestingHarness.create('/admin/modeles');
    http.expectOne('/integrations/models').flush(inventoryModels);
    metadata('deployment');
    harness.detectChanges();
    expect(TestBed.inject(Router).url).toBe('/inventory/vra/deployment');
    expect(harness.routeNativeElement?.querySelector('h1')?.textContent).toBe('Déploiements');
  });

  it('navigates across model import menus without showing the previous instances', async () => {
    sessionStub.role.set('admin');
    const harness = await RouterTestingHarness.create('/admin/integrations/vra/imports');
    http.expectOne('/integrations/models').flush(inventoryModels.map(m => ({ ...m, instance_fields: [] })));
    const previousInstances = http.expectOne('/cred/integrations/vra');
    harness.detectChanges();
    const nav = harness.routeNativeElement!.querySelector('nav')!;
    const link = nav.querySelector<HTMLAnchorElement>('a[href="/admin/integrations/lab/imports"]')!;
    const modelMenu = link.closest('details')!;
    modelMenu.querySelector('summary')!.click();
    link.click();
    await harness.fixture.whenStable();
    expect(previousInstances.cancelled).toBe(true);
    http.expectOne('/cred/integrations/lab').flush([]);
    harness.detectChanges();
    expect(harness.routeNativeElement?.querySelector('h1')?.textContent).toContain('Imports de l’intégration lab');
    expect(link.getAttribute('aria-current')).toBe('page');
    expect(modelMenu.open).toBe(true);
    expect(modelMenu.parentElement?.closest('details')?.open).toBe(true);
    expect(modelMenu.querySelector('a[href="/admin/integrations/lab"]')).toBeTruthy();
    expect(nav.querySelector<HTMLSelectElement>('select#menu-integration')!.value).toBe('lab');
    expect(nav.querySelector('a[href="/inventory/lab/asset"]')).toBeTruthy();
  });
});
