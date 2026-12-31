import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { firstValueFrom } from 'rxjs';
import { IntegrationCatalogService } from './integration-catalog.service';
import { IntegrationsPage } from './integrations-page';
import { inventoryModels } from './inventory-fixtures';
import { MenuSummaryService } from './menu-summary.service';
import { menuSummaryStub } from './menu-summary.testing';

describe('IntegrationsPage', () => {
  const vra = {
    manifest_version: 1, id: 'vra', version: '0.1.0',
    name: 'VMware Aria Automation', icon: 'vRA', description: 'Gérer les connexions vRA',
    object_types: [], package_api: null,
  };

  beforeEach(() => {
    TestBed.configureTestingModule({
      imports: [IntegrationsPage],
      providers: [provideRouter([]), provideHttpClient(), provideHttpClientTesting(), { provide: MenuSummaryService, useValue: menuSummaryStub }],
    });
  });
  afterEach(() => localStorage.removeItem('oap.menu.integration'));

  it('displays catalogue models and only links supported administration pages', () => {
    const fixture = TestBed.createComponent(IntegrationsPage);
    fixture.detectChanges();
    const http = TestBed.inject(HttpTestingController);
    http.expectOne('/integrations/models').flush([
      { ...vra, package_api: 1, instance_fields: [] }, { ...vra, id: 'vcenter', name: 'vCenter', icon: 'VC' },
    ]);
    fixture.detectChanges();
    const element = fixture.nativeElement as HTMLElement;
    expect(element.querySelector('a.integration-tile')?.getAttribute('href')).toBe('/admin/integrations/vra');
    expect(element.textContent).toContain('vCenter');
    expect(element.textContent).toContain('Administration de cette intégration non disponible.');
    expect(element.querySelectorAll('a.integration-tile').length).toBe(1);
    http.verify();
  });

  it('keeps API 2 administration and inventory available alongside API 1', async () => {
    const fixture = TestBed.createComponent(IntegrationsPage);
    fixture.detectChanges();
    const http = TestBed.inject(HttpTestingController);
    http.expectOne('/integrations/models').flush([
      inventoryModels[0], { ...inventoryModels[1], package_api: 2, instance_fields: [] },
    ]);
    fixture.detectChanges();
    const page = fixture.nativeElement as HTMLElement;
    expect(page.querySelector('a.integration-tile')?.getAttribute('href')).toBe('/admin/integrations/lab');
    const picker = page.querySelector<HTMLSelectElement>('select#menu-integration')!;
    picker.value = 'lab';
    picker.dispatchEvent(new Event('change'));
    fixture.detectChanges();
    expect(page.querySelector('a[href="/inventory/lab/asset"]')).not.toBeNull();
    const inventory = await firstValueFrom(TestBed.inject(IntegrationCatalogService).inventory('lab', 'asset'));
    expect(inventory.definition.id).toBe('asset');
    http.verify();
  });

  it.each([{ manifest_version: 2 }, { package_api: 3 }])('reports invalid catalogue responses %o', invalid => {
    const fixture = TestBed.createComponent(IntegrationsPage);
    fixture.detectChanges();
    const http = TestBed.inject(HttpTestingController);
    http.expectOne('/integrations/models').flush([{ ...vra, ...invalid }]);
    fixture.detectChanges();
    expect((fixture.nativeElement as HTMLElement).querySelector('[role="alert"]')?.textContent)
      .toContain('Impossible de charger');
    http.verify();
  });

  it.each([
    { ...inventoryModels[1].object_types[0], filters: ['not_a_field'] },
    { ...inventoryModels[1].object_types[0], relations: [{ name: 'items', object_type: 'missing', field: 'parent.id' }] },
  ])('does not build menus from inconsistent object metadata', definition => {
    const fixture = TestBed.createComponent(IntegrationsPage);
    fixture.detectChanges();
    const http = TestBed.inject(HttpTestingController);
    http.expectOne('/integrations/models').flush([{ ...inventoryModels[1], object_types: [definition] }]);
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain('Impossible de charger');
    expect(fixture.nativeElement.querySelector('a[href="/inventory/lab/asset"]')).toBeNull();
    http.verify();
  });
});
